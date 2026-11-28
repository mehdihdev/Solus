"""SOLUSDEV-330 (P9H review round 2, findings 3, 4, 6): the look scheduler's book of a test's
arms of the 5 s cadence.

`LookScheduler.set_test_running` arms through here. An arm is keyed by (project, the INPUT
session the test passed) and remembers the session it armed (its target: the owner's live camera
session of the robot, or the input itself), the input's device refs taken once at the arm,
whether it is direct (the input is the target) and its deadline on the scheduler's monotonic
clock (None: no end). A disarm pops the stored arm and uses ITS target, so it never maps again.
A target is armed while some live arm targets it; an arm past its deadline is dead, dropped
where the book is read. A direct arm's timed looks are never gated; a mapped arm's are taken only
while a routine moves (or is reserved) on one of its refs: Robot Onboarding's routine registry,
read only and in memory. Plain data; logs carry ids and counts only."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

logger = logging.getLogger(__name__)

#: the most arms the book holds; past it the oldest is dropped (and said)
LOOK_TEST_ARMS_MAX: Final = 256

_LtaKey = tuple[UUID, UUID]  # (project, the input session)
_LtaRunning = Callable[[str], bool]


@dataclass(frozen=True, slots=True)
class LookTestArm:
    """One test's arm of the cadence."""

    target: UUID
    refs: frozenset[str]
    direct: bool
    deadline: float | None  # the scheduler's monotonic clock; None: no end

    def live(self, now: float) -> bool:
        return self.deadline is None or now < self.deadline

    def moving(self, running_on: _LtaRunning) -> bool:
        """Its timed looks may be taken now: a direct arm's always, a mapped arm's while a routine
        moves on one of its device refs."""
        return self.direct or any(running_on(ref) for ref in sorted(self.refs))


def look_arm_deadline(until: datetime | None, wall: datetime, mono: float) -> float | None:
    """`until` (an aware moment) on the monotonic clock that reads `mono` at `wall`."""
    return None if until is None else mono + (until - wall).total_seconds()


def routine_moving_on(device_ref: str) -> bool:
    """A routine moves, or is reserved, on the adapter: Robot Onboarding's registry, read only
    (in memory, no I/O). Read at the call, as `runs/routine_stop.py` reads it."""
    from solus_api.hardware.routines import ROUTINES

    return ROUTINES.running_on(device_ref)


def set_test_arm[R](
    book: LookTestArms,
    project: UUID,
    session: UUID,
    on: bool,
    *,
    target_of: Callable[[], UUID],
    record_of: Callable[[UUID], R | None],
    refs: frozenset[str],
    deadline: float | None,
) -> R | None:
    """The body of `LookScheduler.set_test_running` (moved out of `look_scheduler.py`). On: the
    target is mapped once (`target_of`) and, when it is a live camera's record, the arm is kept.
    Off: the stored arm is popped and ITS target used; mapped only when none is stored. Answers
    the target's record, or None (then nothing was stored)."""
    arm = None if on else book.pop(project, session)
    target = arm.target if arm is not None else target_of()
    record = record_of(target)
    if record is not None and on:
        book.put(project, session, LookTestArm(target, refs, target == session, deadline))
    return record


class LookTestArms:
    """The book: at most `LOOK_TEST_ARMS_MAX` arms, oldest first."""

    def __init__(self) -> None:
        self._arms: dict[_LtaKey, LookTestArm] = {}

    def __len__(self) -> int:
        return len(self._arms)

    def put(self, project: UUID, session: UUID, arm: LookTestArm) -> None:
        """Store `arm` for the input session; a second arm of the same input replaces the first."""
        self._arms.pop((project, session), None)
        if len(self._arms) >= LOOK_TEST_ARMS_MAX:
            oldest = next(iter(self._arms))
            del self._arms[oldest]
            logger.warning(
                "look test arm dropped: book full project=%s session=%s", oldest[0], oldest[1]
            )
        self._arms[(project, session)] = arm

    def pop(self, project: UUID, session: UUID) -> LookTestArm | None:
        return self._arms.pop((project, session), None)

    def forget(self, project: UUID, target: UUID) -> None:
        """The target session ended: every arm of it goes."""
        for key in [key for key, arm in self._arms.items() if self._of(key, arm, project, target)]:
            del self._arms[key]

    def armed(self, project: UUID, target: UUID, now: float) -> bool:
        """Some live arm targets the session (`SessionLooksOut.test_running`)."""
        return bool(self._on(project, target, now))

    def count(self, project: UUID, target: UUID, now: float) -> int:
        """How many live arms target the session (1 after an arm: it was the first)."""
        return len(self._on(project, target, now))

    def gate_open(self, project: UUID, target: UUID, now: float, running_on: _LtaRunning) -> bool:
        """A timed look on the session may be taken now: some live arm of it is moving."""
        return any(arm.moving(running_on) for arm in self._on(project, target, now))

    def _on(self, project: UUID, target: UUID, now: float) -> list[LookTestArm]:
        dead = [key for key, arm in self._arms.items() if not arm.live(now)]
        for key in dead:
            del self._arms[key]
        if dead:
            logger.info("look test arms ended: past their deadline n=%s", len(dead))
        return [arm for key, arm in self._arms.items() if self._of(key, arm, project, target)]

    @staticmethod
    def _of(key: _LtaKey, arm: LookTestArm, project: UUID, target: UUID) -> bool:
        return key[0] == project and arm.target == target
