"""Which saved tests are on which bench session, in memory (SOLUSDEV-330 P9 review round 3).

`bench.run_test` closes a session a test opened once the last test on it ends. "Does another test
still use this session?" is answered here, from state that changes in the same event-loop step as
the decision, with no await between the read and the act:

- `enter`: in the step in which a test's open or attach returns (`open_bench_session`), with the
  test's seat (its entry id and its mark's expiry) and whether that call opened the session. A
  session that is being closed is not `attachable`: an open treats it as absent.
- `leave`: once per test at its end (its judge, the take-over of its expired mark, the undo of a
  failed start). It answers `close` only when no UNEXPIRED test is left on the session, a test
  opened it and no person's open attached to it (read at that moment), and marks the session as
  being closed in the same step. An expired test that nobody judges never pins a session.
- `closed`: after the close, whatever it answered.

The stored running marks keep their own rules (persistence, expiry, `claim`); they decide no close.

The seats live in this process, as the sessions do (`SessionManager`): an API restart loses both
together, since every session ends at a restart. One registry serves the process
(`SIM_TEST_SEATS`), module-level like the session manager it mirrors rather than a field of
`BenchDeps`: every caller of `open_bench_session` and every runner call of one process must see the
same seats, and keys are (project id, session id), so two managers never share a key. It is
bounded: a seat goes when its session closes, ends or is gone (checked at every `enter`), and a
seat's expired tests are dropped at every `enter` and `leave` of that seat."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal
from uuid import UUID

from solus_api.livebench.sessions import SessionNotFoundError

#: Why a `leave` answered as it did; only `close` asks the caller to close the session.
SimTestLeave = Literal["close", "in_use", "person", "not_test_opened", "gone", "closing"]
_StaKey = tuple[UUID, UUID]


@dataclass(frozen=True)
class SimTestSeat:
    """One test's place on a session: its entry and the expiry of the mark it stores."""

    entry_id: UUID
    expires_at: datetime


@dataclass
class _StaSession:
    tests: Counter[SimTestSeat] = field(default_factory=Counter)
    test_opened: bool = False
    closing: bool = False

    def drop_expired(self, now: datetime) -> None:
        for seat in [seat for seat in self.tests if seat.expires_at <= now]:
            del self.tests[seat]


def _sta_gone(manager: Any, project_id: UUID, session_id: UUID) -> bool:
    try:
        return bool(manager.get(project_id, session_id).status == "ended")
    except SessionNotFoundError:
        return True


def _sta_person(manager: Any, project_id: UUID, session_id: UUID) -> bool:
    try:
        return bool(manager.person_attached(project_id, session_id))
    except SessionNotFoundError:
        return False


class SimTestSeats:
    """The seats of saved tests per (project, session). Every method is synchronous."""

    def __init__(self) -> None:
        self._sessions: dict[_StaKey, _StaSession] = {}

    def __len__(self) -> int:
        return len(self._sessions)

    def tests_on(self, project_id: UUID, session_id: UUID) -> int:
        held = self._sessions.get((project_id, session_id))
        return 0 if held is None else sum(held.tests.values())

    def attachable(self, project_id: UUID, session_id: UUID) -> bool:
        """False while the session is being closed by a test's end."""
        held = self._sessions.get((project_id, session_id))
        return held is None or not held.closing

    def enter(
        self,
        manager: Any,
        project_id: UUID,
        session_id: UUID,
        seat: SimTestSeat,
        now: datetime,
        *,
        opened: bool,
    ) -> None:
        """A test is on the session from now on (`opened`: its own call opened it)."""
        self._sta_prune(manager)
        held = self._sessions.setdefault((project_id, session_id), _StaSession())
        held.drop_expired(now)
        held.tests[seat] += 1
        held.test_opened = held.test_opened or opened

    def leave(
        self,
        manager: Any,
        project_id: UUID,
        session_id: UUID,
        seat: SimTestSeat,
        now: datetime,
        *,
        opened: bool,
    ) -> SimTestLeave:
        """The test's end. `opened`: what the test knows it opened (its stored mark), which
        decides for a session this process holds no seat of."""
        key = (project_id, session_id)
        held = self._sessions.pop(key, None) or _StaSession(test_opened=opened)
        if held.tests[seat] > 0:
            held.tests[seat] -= 1
        held.tests = +held.tests  # drops the seats counted down to nothing
        held.drop_expired(now)
        answer = self._sta_decide(manager, key, held, opened=opened)
        if answer in ("close", "closing", "in_use"):
            self._sessions[key] = held
        return answer

    def closed(self, project_id: UUID, session_id: UUID) -> None:
        """The close a `leave` asked for is over (done or failed): the seat goes."""
        self._sessions.pop((project_id, session_id), None)

    @staticmethod
    def _sta_decide(manager: Any, key: _StaKey, held: _StaSession, *, opened: bool) -> SimTestLeave:
        if _sta_gone(manager, *key):
            return "gone"
        if held.closing:
            return "closing"
        if held.tests:
            return "in_use"
        if not (held.test_opened or opened):
            return "not_test_opened"
        if _sta_person(manager, *key):
            return "person"
        held.closing = True
        return "close"

    def _sta_prune(self, manager: Any) -> None:
        for key in [key for key in self._sessions if _sta_gone(manager, *key)]:
            del self._sessions[key]


SIM_TEST_SEATS: Final = SimTestSeats()
