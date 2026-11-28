"""The in-memory seats of saved tests on bench sessions (SOLUSDEV-330 P9 review round 3, ruling A).

Whether another test still uses a session is answered from memory that changes in the same
event-loop step as the decision: `enter` when a test's open or attach returns, `leave` once per
test at its end. Only the last UNEXPIRED test to leave a session a test opened closes it, unless a
person's open attached to it; the session is then being closed and no test attaches to it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.livebench.sim_tests.sim_test_attached import SimTestSeat, SimTestSeats

_TR3_T0 = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
_TR3_LIVE = _TR3_T0 + timedelta(minutes=5)
_TR3_PROJECT = uuid.uuid4()


class _Tr3Manager:
    """The session manager as the seats read it: a session's status and its person flag."""

    def __init__(self) -> None:
        self.status: dict[uuid.UUID, str] = {}
        self.persons: set[uuid.UUID] = set()

    def get(self, project_id: uuid.UUID, session_id: uuid.UUID) -> Any:
        if session_id not in self.status:
            raise SessionNotFoundError(str(session_id))
        return SimpleNamespace(status=self.status[session_id])

    def person_attached(
        self, project_id: uuid.UUID, session_id: uuid.UUID, *, mark: bool = False
    ) -> bool:
        if session_id not in self.status:
            raise SessionNotFoundError(str(session_id))
        if mark:
            self.persons.add(session_id)
        return session_id in self.persons


@pytest.fixture
def tr3_manager() -> _Tr3Manager:
    return _Tr3Manager()


def _tr3_session(tr3_manager: _Tr3Manager) -> uuid.UUID:
    session_id = uuid.uuid4()
    tr3_manager.status[session_id] = "active"
    return session_id


def _tr3_seat(expires_at: datetime = _TR3_LIVE) -> SimTestSeat:
    return SimTestSeat(entry_id=uuid.uuid4(), expires_at=expires_at)


def test_the_last_of_two_tests_on_a_session_a_test_opened_closes_it_in_either_order(
    tr3_manager: _Tr3Manager,
) -> None:
    m, p, t0 = tr3_manager, _TR3_PROJECT, _TR3_T0
    for first_out in (0, 1):
        seats, session_id = SimTestSeats(), _tr3_session(m)
        tests = [_tr3_seat(), _tr3_seat()]
        seats.enter(m, p, session_id, tests[0], t0, opened=True)
        seats.enter(m, p, session_id, tests[1], t0, opened=False)
        first, last = tests[first_out], tests[1 - first_out]

        assert seats.leave(m, p, session_id, first, t0, opened=first is tests[0]) == "in_use"
        assert seats.leave(m, p, session_id, last, t0, opened=last is tests[0]) == "close"
        assert not seats.attachable(p, session_id)  # being closed
        seats.closed(p, session_id)
        assert len(seats) == 0


def test_an_expired_test_that_never_leaves_does_not_keep_the_session(
    tr3_manager: _Tr3Manager,
) -> None:
    m, p, t0 = tr3_manager, _TR3_PROJECT, _TR3_T0
    seats, session_id = SimTestSeats(), _tr3_session(m)
    expired, live = _tr3_seat(t0 - timedelta(seconds=1)), _tr3_seat()
    seats.enter(m, p, session_id, expired, t0 - timedelta(hours=1), opened=True)
    seats.enter(m, p, session_id, live, t0, opened=False)

    assert seats.leave(m, p, session_id, live, t0, opened=False) == "close"


def test_an_unexpired_test_still_on_the_session_keeps_it(tr3_manager: _Tr3Manager) -> None:
    m, p, t0 = tr3_manager, _TR3_PROJECT, _TR3_T0
    seats, session_id = SimTestSeats(), _tr3_session(m)
    opener, attached = _tr3_seat(), _tr3_seat()
    seats.enter(m, p, session_id, opener, t0, opened=True)
    seats.enter(m, p, session_id, attached, t0, opened=False)

    assert seats.leave(m, p, session_id, opener, t0, opened=True) == "in_use"
    assert seats.attachable(p, session_id)


def test_a_session_a_person_attached_to_or_no_test_opened_is_never_closed(
    tr3_manager: _Tr3Manager,
) -> None:
    m, p, t0 = tr3_manager, _TR3_PROJECT, _TR3_T0
    seats, theirs, persons = SimTestSeats(), _tr3_session(m), _tr3_session(m)
    test, other = _tr3_seat(), _tr3_seat()
    seats.enter(m, p, theirs, test, t0, opened=True)
    m.person_attached(p, theirs, mark=True)
    seats.enter(m, p, persons, other, t0, opened=False)

    assert seats.leave(m, p, theirs, test, t0, opened=True) == "person"
    assert seats.leave(m, p, persons, other, t0, opened=False) == "not_test_opened"
    assert len(seats) == 0


def test_a_session_already_ended_or_gone_is_not_closed_again(tr3_manager: _Tr3Manager) -> None:
    m, p, t0 = tr3_manager, _TR3_PROJECT, _TR3_T0
    seats, ended, gone = SimTestSeats(), _tr3_session(m), _tr3_session(m)
    one, two = _tr3_seat(), _tr3_seat()
    seats.enter(m, p, ended, one, t0, opened=True)
    seats.enter(m, p, gone, two, t0, opened=True)
    m.status[ended] = "ended"
    del m.status[gone]

    assert seats.leave(m, p, ended, one, t0, opened=True) == "gone"
    assert seats.leave(m, p, gone, two, t0, opened=True) == "gone"
    assert len(seats) == 0


def test_a_second_leave_while_the_session_is_being_closed_closes_nothing(
    tr3_manager: _Tr3Manager,
) -> None:
    m, p, t0 = tr3_manager, _TR3_PROJECT, _TR3_T0
    seats, session_id = SimTestSeats(), _tr3_session(m)
    one = _tr3_seat()
    seats.enter(m, p, session_id, one, t0, opened=True)
    assert seats.leave(m, p, session_id, one, t0, opened=True) == "close"

    assert seats.leave(m, p, session_id, _tr3_seat(), t0, opened=True) == "closing"


def test_a_test_with_no_seat_that_opened_a_live_session_closes_it(
    tr3_manager: _Tr3Manager,
) -> None:
    """A mark whose seat is not known decides by what the test itself opened (memory and the
    sessions are lost together at a restart, so this is a session nobody else entered)."""
    m, p, t0 = tr3_manager, _TR3_PROJECT, _TR3_T0
    seats, session_id = SimTestSeats(), _tr3_session(m)
    assert seats.leave(m, p, session_id, _tr3_seat(), t0, opened=True) == "close"
    seats.closed(p, session_id)
    assert len(seats) == 0


def test_the_same_test_entered_twice_leaves_one_seat_at_a_time(tr3_manager: _Tr3Manager) -> None:
    """Two concurrent starts of ONE test: each is its own seat (entry id and expiry)."""
    m, p, t0 = tr3_manager, _TR3_PROJECT, _TR3_T0
    seats, session_id = SimTestSeats(), _tr3_session(m)
    entry = uuid.uuid4()
    first = SimTestSeat(entry, _TR3_LIVE)
    second = SimTestSeat(entry, _TR3_LIVE + timedelta(microseconds=1))
    seats.enter(m, p, session_id, first, t0, opened=True)
    seats.enter(m, p, session_id, second, t0, opened=False)

    assert seats.leave(m, p, session_id, first, t0, opened=True) == "in_use"
    assert seats.leave(m, p, session_id, second, t0, opened=False) == "close"


def test_the_seats_cannot_grow_without_limit(tr3_manager: _Tr3Manager) -> None:
    """A session that ended or is gone loses its seat at the next enter, and a seat's expired
    tests are dropped then too: what is kept is bounded by the live sessions and their live
    tests, however many tests were started and never judged."""
    m, p, t0 = tr3_manager, _TR3_PROJECT, _TR3_T0
    seats = SimTestSeats()
    for _ in range(1000):
        session_id = _tr3_session(m)
        seats.enter(m, p, session_id, _tr3_seat(), t0, opened=True)
        m.status[session_id] = "ended"
    kept = _tr3_session(m)
    for minute in range(1000):  # one never-judged test after another, each expired in turn
        at = t0 + timedelta(minutes=minute)
        seats.enter(m, p, kept, _tr3_seat(at + timedelta(seconds=30)), at, opened=True)

    assert len(seats) == 1
    assert seats.tests_on(p, kept) == 1
