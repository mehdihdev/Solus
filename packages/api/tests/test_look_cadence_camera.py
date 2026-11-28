"""SOLUSDEV-330 (fix lanes W2, W3): a test's 5 s look cadence reaches its OWNER's camera session,
and on hardware only while the test's routine moves.

A test's start calls `LookScheduler.set_test_running` with the TEST's session (on hardware, the
robot's own bus session). Cameras stream in their owner's own `local_media` session of the same
robot, so the seam maps the session to its owner's live camera session of its robot, found as a
finding's look finds it (`look_live.camera_session`). Never another member's, never another
robot's; a sim session and a camera session passed directly behave as before.

W3 (P9H review round 2, findings 3, 4, 6): the scheduler keeps a book of arms
(`look_test_arms.py`). A MAPPED arm's timed looks are taken only while a routine moves on the bus
session's own adapter (`ROUTINES.running_on`, a double here); an arm ends at its `until`; a
disarm uses the target its arm stored. The cases of W2 that armed through the bus session now
start a routine on its adapter: before W3 their looks came with no routine running.

The rig of `test_look_scheduler.py`: the replay adapter (no network, no real model), a fake
still broker, a fake clock (its wall clock starts at `_TLSC_T0`)."""

# ruff: noqa: F401, F811 — the rig's fixture is imported into this namespace for pytest to find

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from solus_api.hardware.routines import ROUTINES
from solus_api.livebench.looks.look_types import LookResult
from solus_api.models import SolMode
from test_look_scheduler import _tlsc_arm, _tlsc_eventually, _tlsc_finding, _TlscRig, tlsc
from test_sessions import FakeConn, _start

BUS_REF, OTHER_REF = "usb:TLCC-BUS", "usb:TLCC-OTHER"


@pytest.fixture
def moving(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The adapters a routine moves on: Robot Onboarding's registry, read through its one name."""
    refs: set[str] = set()
    monkeypatch.setattr(ROUTINES, "running_on", lambda ref: ref in refs)
    return refs


async def _tlcc_bus(
    rig: _TlscRig, owner: uuid.UUID, robot: uuid.UUID | None = None, ref: str = BUS_REF
) -> uuid.UUID:
    """The robot's own bus session, as a hardware test runs on it: real, no camera in it."""
    record = await _start(
        rig.manager, rig.project, FakeConn(), mode="real", provider="serial",
        owner_user_id=owner, robot_entity_id=robot or rig.robot, device={"device_ref": ref},
    )  # fmt: skip
    return uuid.UUID(str(record.id))


def _tlcc_running(rig: _TlscRig, camera: uuid.UUID) -> bool:
    status = rig.scheduler.status(rig.project, camera)
    assert status is not None
    return status.test_running


async def test_a_test_on_the_bus_session_looks_on_its_owners_camera_session_every_5_s(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    moving.add(BUS_REF)  # W3: the routine moves from the arm on
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True
    await tlsc.clock.advance(4.5)
    assert tlsc.calls(camera) == {}  # none before the first period
    await tlsc.clock.advance(11)  # 5, 10 and 15 s after the start
    assert tlsc.calls(camera) == {"look": 3} and tlsc.calls(bus) == {}
    assert {ask["session"] for ask in tlsc.broker.asks} == {camera}
    status = tlsc.scheduler.status(tlsc.project, camera)
    assert status is not None and status.test_running and status.used == 3
    assert tlsc.scheduler.status(tlsc.project, bus) is None
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, False) is True
    await tlsc.clock.advance(16)
    assert tlsc.calls(camera) == {"look": 3}
    status = tlsc.scheduler.status(tlsc.project, camera)
    assert status is not None and not status.test_running
    assert len(tlsc.adapter.sent) == 3  # the replay adapter: no real model


async def test_another_members_camera_and_another_robots_camera_are_never_armed(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    theirs = await tlsc.started(tlsc.bob, tlsc.cam1)  # bob's camera of the test's robot
    arm, other = await _tlsc_arm(tlsc)  # alice's camera of ANOTHER robot
    mine = await _tlcc_bus(tlsc, tlsc.alice_id)
    moving.update({BUS_REF, OTHER_REF})
    assert tlsc.scheduler.set_test_running(tlsc.project, mine, True) is False
    bobs = await _tlcc_bus(tlsc, tlsc.bob_id, arm.robot, OTHER_REF)  # bob's test, other robot
    assert tlsc.scheduler.set_test_running(tlsc.project, bobs, True) is False
    await tlsc.clock.advance(16)
    assert tlsc.calls(theirs) == {} and tlsc.calls(other) == {} and tlsc.gateway.calls == []
    for camera in (theirs, other):
        assert not _tlcc_running(tlsc, camera)


async def test_the_camera_session_ending_mid_test_raises_nothing_and_a_later_off_is_false(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    moving.add(BUS_REF)
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True
    await tlsc.clock.advance(6)
    assert tlsc.calls(camera) == {"look": 1}
    await tlsc.manager.stop(tlsc.project, camera)
    await tlsc.clock.advance(12)
    assert (tlsc.project, camera) not in tlsc.scheduler._records
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, False) is False
    assert tlsc.calls(camera) == {"look": 1}


async def test_a_camera_started_after_the_tests_start_is_not_armed(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    moving.add(BUS_REF)
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is False
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    await tlsc.clock.advance(16)
    assert tlsc.calls(camera) == {}  # the seam is called once, at the test's start
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True  # a call arms it


async def test_a_sim_session_answers_false_and_a_camera_session_passed_directly_as_before(
    tlsc: _TlscRig,
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    sim = await _start(
        tlsc.manager, tlsc.project, FakeConn(), owner_user_id=tlsc.alice_id,
        robot_entity_id=tlsc.robot,
    )  # fmt: skip
    assert tlsc.scheduler.set_test_running(tlsc.project, sim.id, True) is False
    assert tlsc.scheduler.set_test_running(tlsc.project, uuid.uuid4(), True) is False
    await tlsc.clock.advance(6)
    assert tlsc.calls(camera) == {}
    assert tlsc.scheduler.set_test_running(tlsc.project, camera, True) is True
    await tlsc.clock.advance(6)
    assert tlsc.calls(camera) == {"look": 1}


# --- W3: the arm waits for the motion, ends, and disarms what it armed ---
async def test_a_mapped_arm_with_no_routine_on_its_adapter_spends_nothing(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    moving.add(OTHER_REF)  # a routine on ANOTHER adapter opens nothing
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True
    await tlsc.clock.advance(60, step=1.0)
    assert tlsc.calls(camera) == {} and tlsc.adapter.sent == [] and tlsc.broker.asks == []
    status = tlsc.scheduler.status(tlsc.project, camera)
    assert status is not None and status.used == 0 and status.test_running


async def test_looks_start_within_a_tick_of_the_routine_and_stop_when_it_ends(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True
    await tlsc.clock.advance(40, step=1.0)
    assert tlsc.calls(camera) == {}
    moving.add(BUS_REF)  # the card is approved 40 s after the arm: the routine moves
    await tlsc.clock.advance(0.5)
    assert tlsc.calls(camera) == {}  # the gate is read on the record's next tick
    await tlsc.clock.advance(0.5)
    assert tlsc.calls(camera) == {"look": 1}  # at 41 s: the arming is more than 5 s old
    await tlsc.clock.advance(4.5)
    assert tlsc.calls(camera) == {"look": 1}
    await tlsc.clock.advance(0.5)
    assert tlsc.calls(camera) == {"look": 2}  # 46 s: one period later
    await tlsc.clock.advance(5)
    assert tlsc.calls(camera) == {"look": 3}  # 51 s
    moving.clear()  # the routine ended
    await tlsc.clock.advance(20, step=1.0)
    assert tlsc.calls(camera) == {"look": 3} and len(tlsc.adapter.sent) == 3
    assert _tlcc_running(tlsc, camera)  # still armed until the judge or the end


async def test_an_unjudged_test_ends_at_its_until(tlsc: _TlscRig, moving: set[str]) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    until = tlsc.clock.utc() + timedelta(seconds=30)
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True, until=until) is True
    assert _tlcc_running(tlsc, camera)
    await tlsc.clock.advance(31, step=1.0)
    assert not _tlcc_running(tlsc, camera)
    moving.add(BUS_REF)  # a later routine on the same adapter
    await tlsc.clock.advance(20, step=1.0)
    assert tlsc.calls(camera) == {} and tlsc.adapter.sent == []
    assert not _tlcc_running(tlsc, camera)


async def test_two_brains_one_disarm_leaves_the_other_tests_looks_on(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    s1 = await _tlcc_bus(tlsc, tlsc.alice_id, ref=BUS_REF)  # test B's brain
    s2 = await _tlcc_bus(tlsc, tlsc.alice_id, ref=OTHER_REF)  # test A's brain
    assert tlsc.scheduler.set_test_running(tlsc.project, s2, True) is True  # test A
    assert tlsc.scheduler.set_test_running(tlsc.project, s1, True) is True  # test B
    assert tlsc.scheduler.set_test_running(tlsc.project, s2, False) is True  # A judged
    assert _tlcc_running(tlsc, camera)
    moving.add(BUS_REF)  # B's routine moves on S1's adapter
    await tlsc.clock.advance(11)
    assert tlsc.calls(camera) == {"look": 2}  # at 5 and 10 s
    assert tlsc.scheduler.set_test_running(tlsc.project, s1, False) is True  # B judged
    assert not _tlcc_running(tlsc, camera)
    await tlsc.clock.advance(11)
    assert tlsc.calls(camera) == {"look": 2}


async def test_a_disarm_after_the_bus_session_was_evicted_still_switches_its_camera_off(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True
    await tlsc.manager.stop(tlsc.project, bus)
    tlsc.manager._ended[tlsc.project].clear()  # evicted: more than 32 sessions ended since
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, False) is True
    assert not _tlcc_running(tlsc, camera)
    moving.add(BUS_REF)
    await tlsc.clock.advance(11)
    assert tlsc.calls(camera) == {}


async def test_a_camera_session_armed_directly_looks_every_5_s_with_no_routine(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    assert tlsc.scheduler.set_test_running(tlsc.project, camera, True) is True
    await tlsc.clock.advance(16)
    assert tlsc.calls(camera) == {"look": 3} and moving == set()


# --- W3, review round 3: a parked timed look obeys the gate; only the first arm sets the clock ---
def _tlcc_used(rig: _TlscRig, camera: uuid.UUID) -> int:
    status = rig.scheduler.status(rig.project, camera)
    assert status is not None
    return status.used


def _tlcc_parked(rig: _TlscRig, camera: uuid.UUID) -> str | None:
    record = rig.scheduler._records.get((rig.project, camera))
    pending = None if record is None else record.pending
    return None if pending is None else pending.kind


async def _tlcc_person_look(rig: _TlscRig, camera: uuid.UUID) -> None:
    asked = await rig.scheduler.look_now(
        rig.project, camera, asker=rig.alice_id, team_id=rig.team_id, part_id=None,
        question=None, turn=None, turn_id=None, mode=SolMode.GUIDE,
    )  # fmt: skip
    assert asked.called


@pytest.mark.parametrize("closes", ["routine_ends", "judged"])
async def test_a_timed_look_put_off_by_spacing_is_dropped_when_the_gate_closes(
    tlsc: _TlscRig, moving: set[str], closes: str
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True
    await tlsc.clock.advance(40, step=1.0)
    await _tlcc_person_look(tlsc, camera)  # t=40: the tool's own look, admitted
    sent, used = len(tlsc.adapter.sent), _tlcc_used(tlsc, camera)
    moving.add(BUS_REF)  # the routine moves
    await tlsc.clock.advance(1.5)  # t=41: the gate reads open, the cadence comes due: spacing
    assert _tlcc_parked(tlsc, camera) == "cadence"
    if closes == "routine_ends":
        moving.clear()
    else:
        assert tlsc.scheduler.set_test_running(tlsc.project, bus, False) is True
    await tlsc.clock.advance(10, step=0.5)  # past the retry
    assert len(tlsc.adapter.sent) == sent and _tlcc_used(tlsc, camera) == used
    assert _tlcc_parked(tlsc, camera) is None


async def test_a_timed_look_put_off_by_a_look_in_flight_is_dropped_when_the_gate_closes(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True
    await tlsc.clock.advance(40, step=1.0)
    held = tlsc.guards.admit(  # a person's look in flight on the camera session
        bucket=camera, user_id=tlsc.alice_id, team_id=tlsc.team_id, scheduled=False
    )
    assert held is None
    moving.add(BUS_REF)
    await tlsc.clock.advance(1.5)
    assert _tlcc_parked(tlsc, camera) == "cadence"
    moving.clear()  # the routine ended while the look was in flight
    await tlsc.clock.advance(2)
    tlsc.guards.finish(bucket=camera, result=LookResult("looked", "A bench.", None, 1, True))
    await tlsc.clock.advance(10, step=0.5)
    assert tlsc.adapter.sent == [] and tlsc.calls(camera) == {}
    assert _tlcc_parked(tlsc, camera) is None


async def test_a_parked_finding_look_still_fires_with_no_arm(tlsc: _TlscRig) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    held = tlsc.guards.admit(
        bucket=camera, user_id=tlsc.alice_id, team_id=tlsc.team_id, scheduled=False
    )
    assert held is None
    found = await _tlsc_finding(tlsc)
    tlsc.scheduler._hear_found((tlsc.project, tlsc.alice_id, tlsc.robot), [found])
    await _tlsc_eventually(lambda: _tlcc_parked(tlsc, camera) == "finding")
    await tlsc.clock.advance(2)
    assert tlsc.calls(camera) == {} and _tlcc_parked(tlsc, camera) == "finding"
    tlsc.guards.finish(bucket=camera, result=LookResult("looked", "A bench.", None, 1, True))
    await tlsc.clock.advance(6)
    assert tlsc.calls(camera) == {"look": 1} and _tlcc_parked(tlsc, camera) is None


async def test_another_tests_disarm_does_not_push_out_a_waiting_tests_first_look(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    s1 = await _tlcc_bus(tlsc, tlsc.alice_id, ref=BUS_REF)  # test B's brain
    s2 = await _tlcc_bus(tlsc, tlsc.alice_id, ref=OTHER_REF)  # test A's brain
    assert tlsc.scheduler.set_test_running(tlsc.project, s2, True) is True
    assert tlsc.scheduler.set_test_running(tlsc.project, s1, True) is True
    await tlsc.clock.advance(20, step=1.0)
    assert tlsc.scheduler.set_test_running(tlsc.project, s2, False) is True  # A judged
    moving.add(BUS_REF)  # B's routine moves from t=20
    await tlsc.clock.advance(1.0)
    assert tlsc.calls(camera) == {"look": 1}  # at the first open read, not at t=25


async def test_a_second_arm_does_not_push_out_a_moving_tests_next_look(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    s1 = await _tlcc_bus(tlsc, tlsc.alice_id, ref=BUS_REF)
    s2 = await _tlcc_bus(tlsc, tlsc.alice_id, ref=OTHER_REF)
    moving.add(BUS_REF)
    assert tlsc.scheduler.set_test_running(tlsc.project, s1, True) is True
    await tlsc.clock.advance(13)
    assert tlsc.calls(camera) == {"look": 2}  # at 5 and 10 s; the next is 2 s away
    assert tlsc.scheduler.set_test_running(tlsc.project, s2, True) is True
    await tlsc.clock.advance(2)
    assert tlsc.calls(camera) == {"look": 3}  # at 15 s, on time


async def test_the_first_arm_on_an_unarmed_camera_waits_one_period(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    moving.add(BUS_REF)
    await tlsc.clock.advance(30, step=1.0)  # the camera ran unarmed
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True
    await tlsc.clock.advance(4.5)
    assert tlsc.calls(camera) == {}
    await tlsc.clock.advance(0.5)
    assert tlsc.calls(camera) == {"look": 1}


async def test_a_first_arm_resets_a_clock_left_in_the_past(
    tlsc: _TlscRig, moving: set[str]
) -> None:
    """P9H review round 4: the case the first-arm reset exists for. The camera was armed and
    disarmed before, so its clock stands in the past; a new first arm must wait one period from
    ITS arming, not look at once."""
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    bus = await _tlcc_bus(tlsc, tlsc.alice_id)
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True  # t=0: clock at 5
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, False) is True
    await tlsc.clock.advance(30, step=1.0)  # t=30: the clock is 25 s in the past
    moving.add(BUS_REF)
    assert tlsc.scheduler.set_test_running(tlsc.project, bus, True) is True  # the first arm again
    await tlsc.clock.advance(4.5)
    assert tlsc.calls(camera) == {}
    await tlsc.clock.advance(0.5)
    assert tlsc.calls(camera) == {"look": 1}


async def test_a_dropped_timed_look_gives_its_period_back(tlsc: _TlscRig, moving: set[str]) -> None:
    """P9H review round 4: a timed look that came due, was parked by spacing and then dropped
    (its routine ended) was never taken, so it must not use up a period: the next routine's
    first look is due as soon as spacing allows, not a full period after the dropped one."""
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    s1 = await _tlcc_bus(tlsc, tlsc.alice_id, ref=BUS_REF)  # test B's brain
    s2 = await _tlcc_bus(tlsc, tlsc.alice_id, ref=OTHER_REF)  # test A's brain
    assert tlsc.scheduler.set_test_running(tlsc.project, s2, True) is True  # t=0
    assert tlsc.scheduler.set_test_running(tlsc.project, s1, True) is True
    await tlsc.clock.advance(20, step=1.0)
    await _tlcc_person_look(tlsc, camera)  # t=20: admitted; spacing holds until 25
    before = tlsc.calls(camera).get("look", 0)
    moving.add(OTHER_REF)  # t=20: A's routine moves
    await tlsc.clock.advance(1.5)  # t=21.5: the cadence came due and is parked by spacing
    assert _tlcc_parked(tlsc, camera) == "cadence"
    moving.clear()  # A's routine ends: the parked look is dropped
    await tlsc.clock.advance(1.0)  # t=22.5
    assert _tlcc_parked(tlsc, camera) is None
    moving.add(BUS_REF)  # B's routine moves from here
    await tlsc.clock.advance(2.0, step=0.5)  # t=24.5: spacing still holds
    assert tlsc.calls(camera).get("look", 0) == before
    await tlsc.clock.advance(1.0, step=0.5)  # t=25.5: due as soon as spacing allows
    assert tlsc.calls(camera).get("look", 0) == before + 1


async def test_changing_the_cadence_seconds_still_resets_the_clock(tlsc: _TlscRig) -> None:
    camera = await tlsc.started(tlsc.alice, tlsc.cam1)
    assert tlsc.scheduler.set_test_running(tlsc.project, camera, True) is True
    await tlsc.clock.advance(4)
    assert tlsc.scheduler.set_cadence(tlsc.project, camera, 10) is not None  # next at 14 s
    await tlsc.clock.advance(9.5)
    assert tlsc.calls(camera) == {}
    await tlsc.clock.advance(0.5)
    assert tlsc.calls(camera) == {"look": 1}
