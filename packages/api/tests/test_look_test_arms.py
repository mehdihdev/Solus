"""SOLUSDEV-330 (fix lane W3, P9H review round 2 findings 3, 4, 6): the scheduler's book of a
test's arms of the look cadence, alone (no database, no scheduler, no model).

An arm is keyed by (project, the INPUT session the test passed): the session it armed (its
target), the input's device refs taken at the arm, whether it is direct (the input is the target)
and its deadline on the scheduler's monotonic clock. A target is armed while some live arm
targets it; an arm past its deadline is dead and dropped where the book is read. A direct arm's
looks are never gated; a mapped arm's only while a routine moves on one of its refs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from solus_api.livebench.looks import look_test_arms as lta
from solus_api.livebench.looks.look_test_arms import (
    LOOK_TEST_ARMS_MAX,
    LookTestArm,
    LookTestArms,
    look_arm_deadline,
)

P, Q = uuid.UUID(int=0xA1), uuid.UUID(int=0xA2)
S1, S2, CAM, OTHER = (uuid.UUID(int=n) for n in (0xB1, 0xB2, 0xC1, 0xC2))


def _mapped(target: uuid.UUID = CAM, *refs: str, deadline: float | None = None) -> LookTestArm:
    return LookTestArm(target, frozenset(refs), direct=False, deadline=deadline)


def _never(ref: str) -> bool:
    raise AssertionError(f"a direct arm never asks the registry ({ref})")


def test_an_arm_arms_its_target_only_in_its_own_project() -> None:
    book = LookTestArms()
    book.put(P, S1, _mapped(CAM, "usb:A"))
    assert book.armed(P, CAM, 0.0)
    assert not book.armed(P, OTHER, 0.0) and not book.armed(Q, CAM, 0.0)


def test_a_second_arm_of_the_same_input_replaces_the_first() -> None:
    book = LookTestArms()
    book.put(P, S1, _mapped(CAM, "usb:A"))
    book.put(P, S1, _mapped(OTHER, "usb:A"))
    assert not book.armed(P, CAM, 0.0) and book.armed(P, OTHER, 0.0)
    assert len(book) == 1


def test_pop_answers_the_stored_arm_once() -> None:
    book = LookTestArms()
    arm = _mapped(CAM, "usb:A")
    book.put(P, S1, arm)
    assert book.pop(P, S1) == arm
    assert book.pop(P, S1) is None and not book.armed(P, CAM, 0.0)


def test_a_shared_target_stays_armed_while_another_inputs_arm_lives() -> None:
    book = LookTestArms()
    book.put(P, S1, _mapped(CAM, "usb:A"))
    book.put(P, S2, _mapped(CAM, "usb:B"))
    book.pop(P, S2)
    assert book.armed(P, CAM, 0.0)
    book.pop(P, S1)
    assert not book.armed(P, CAM, 0.0)


@pytest.mark.parametrize(("now", "live"), [(9.99, True), (10.0, False), (500.0, False)])
def test_an_arm_past_its_deadline_is_dead_and_dropped(now: float, live: bool) -> None:
    book = LookTestArms()
    book.put(P, S1, _mapped(CAM, "usb:A", deadline=10.0))
    assert book.armed(P, CAM, now) is live
    assert len(book) == (1 if live else 0)  # dropped where the book is read
    assert book.gate_open(P, CAM, now, lambda ref: True) is live


def test_an_arm_with_no_deadline_never_ends() -> None:
    book = LookTestArms()
    book.put(P, S1, _mapped(CAM, "usb:A"))
    assert book.armed(P, CAM, 1e12)


def test_a_direct_arm_is_never_gated() -> None:
    book = LookTestArms()
    book.put(P, CAM, LookTestArm(CAM, frozenset(), direct=True, deadline=None))
    assert book.gate_open(P, CAM, 0.0, _never)


def test_a_mapped_arms_gate_follows_the_registry_per_device_ref() -> None:
    book, moving = LookTestArms(), set[str]()
    book.put(P, S1, _mapped(CAM, "usb:A"))
    asked: list[str] = []

    def running_on(ref: str) -> bool:
        asked.append(ref)
        return ref in moving

    assert not book.gate_open(P, CAM, 0.0, running_on)
    moving.add("usb:B")  # another adapter's routine opens nothing
    assert not book.gate_open(P, CAM, 0.0, running_on)
    moving.add("usb:A")
    assert book.gate_open(P, CAM, 0.0, running_on)
    assert set(asked) == {"usb:A"}


def test_two_mapped_arms_on_one_target_open_on_either_ones_routine() -> None:
    book = LookTestArms()
    book.put(P, S1, _mapped(CAM, "usb:A"))
    book.put(P, S2, _mapped(CAM, "usb:B"))
    assert book.gate_open(P, CAM, 0.0, lambda ref: ref == "usb:A")
    book.pop(P, S1)
    assert not book.gate_open(P, CAM, 0.0, lambda ref: ref == "usb:A")
    assert book.gate_open(P, CAM, 0.0, lambda ref: ref == "usb:B")


def test_a_mapped_arm_with_no_device_ref_never_opens() -> None:
    book = LookTestArms()
    book.put(P, S1, _mapped(CAM))
    assert book.armed(P, CAM, 0.0) and not book.gate_open(P, CAM, 0.0, lambda ref: True)


def test_forget_drops_every_arm_of_an_ended_target() -> None:
    book = LookTestArms()
    book.put(P, S1, _mapped(CAM, "usb:A"))
    book.put(P, S2, _mapped(OTHER, "usb:B"))
    book.forget(P, CAM)
    assert not book.armed(P, CAM, 0.0) and book.armed(P, OTHER, 0.0)


def test_a_full_book_drops_its_oldest_arm(caplog: pytest.LogCaptureFixture) -> None:
    book = LookTestArms()
    first = uuid.uuid4()
    book.put(P, first, _mapped(CAM, "usb:A"))
    for _ in range(LOOK_TEST_ARMS_MAX - 1):
        book.put(P, uuid.uuid4(), _mapped(OTHER, "usb:B"))
    with caplog.at_level("WARNING", logger=lta.__name__):
        book.put(P, uuid.uuid4(), _mapped(OTHER, "usb:B"))
    assert len(book) == LOOK_TEST_ARMS_MAX and not book.armed(P, CAM, 0.0)
    assert [r.getMessage() for r in caplog.records] == [
        f"look test arm dropped: book full project={P} session={first}"
    ]


def test_the_deadline_is_the_until_on_the_monotonic_clock() -> None:
    wall = datetime(2026, 11, 24, 9, tzinfo=UTC)
    assert look_arm_deadline(None, wall, 100.0) is None
    assert look_arm_deadline(wall + timedelta(seconds=305), wall, 100.0) == 405.0
    assert look_arm_deadline(wall - timedelta(seconds=5), wall, 100.0) == 95.0  # already dead


def test_the_registry_is_read_through_its_one_name(monkeypatch: pytest.MonkeyPatch) -> None:
    from solus_api.hardware.routines import ROUTINES

    monkeypatch.setattr(ROUTINES, "running_on", lambda ref: ref == "usb:A")
    assert lta.routine_moving_on("usb:A") and not lta.routine_moving_on("usb:B")


def test_count_is_the_live_arms_on_a_target_so_one_after_an_arm_is_the_first() -> None:
    book = LookTestArms()
    book.put(P, S1, _mapped(CAM, "usb:A", deadline=10.0))
    assert book.count(P, CAM, 0.0) == 1  # the first arm on the camera
    book.put(P, S1, _mapped(CAM, "usb:A"))  # the same input again: still the only one
    assert book.count(P, CAM, 0.0) == 1
    book.put(P, S2, _mapped(CAM, "usb:B", deadline=10.0))
    assert book.count(P, CAM, 0.0) == 2 and book.count(Q, CAM, 0.0) == 0
    assert book.count(P, CAM, 10.0) == 1  # S2's arm past its end is not counted
