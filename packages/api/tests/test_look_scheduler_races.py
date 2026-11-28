"""SOLUSDEV-330 P7 review round 1 (findings 16, 17, 18, 20, 21; P7 spec 1.8; bench-sessions.md
16.5 and 11): one watch a session even when two starts race, no watch task escapes `aclose`, a
record's task lives past one failing step (its cadence goes on, an ended session's record is
dropped), a trigger refused `in_flight` waits a tick, not a tenth of a second, and the cap's
`rate_limit.exceeded` is said once a bucket and hour (a recording's bucket is the run and the
person). The rig is
`test_look_scheduler.py`'s (the real look caller on the replay adapter: no model call)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from typing import Any

import pytest
from solus_api.livebench.looks.look_types import LOOK_SESSION_CAP, LookResult
from solus_api.livebench.looks.look_watch import WatchStarted
from solus_api.models import DataEvent, SolMode, User
from sqlalchemy import select, update
from test_look_scheduler import _tlsc_change, _tlsc_eventually, _TlscBuild, _TlscRig, tlsc

__all__ = ["tlsc"]  # the rig's fixture, used here by name


def _tlsr_gated_mode(rig: _TlscRig, monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """The asker's mode is read only once the returned gate opens (a slow database read)."""
    gate, real = asyncio.Event(), rig.scheduler._mode_of

    async def mode_of(user_id: uuid.UUID) -> SolMode:
        await gate.wait()
        return await real(user_id)

    monkeypatch.setattr(rig.scheduler, "_mode_of", mode_of)
    return gate


async def _tlsr_start(rig: _TlscRig, session: uuid.UUID) -> Any:
    return await rig.scheduler.start_watch(
        rig.project, session, asker=rig.alice_id, team_id=rig.team_id, part_id=None, seconds=30
    )


def _tlsr_running(rig: _TlscRig) -> list[Any]:
    return [w for w in rig.scheduler._watches.values() if w.running]


# ---------------------------------------------------------------------------- 16, 17


async def test_two_watch_starts_that_race_make_one_watch(
    tlsc: _TlscRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    gate = _tlsr_gated_mode(tlsc, monkeypatch)
    both = asyncio.gather(_tlsr_start(tlsc, session), _tlsr_start(tlsc, session))
    await asyncio.sleep(0.05)  # both are inside the mode read
    gate.set()
    answers = await asyncio.wait_for(both, 5)
    assert sorted(type(a).__name__ for a in answers) == ["WatchStarted", "str"]
    assert "in_flight" in answers
    (running,) = _tlsr_running(tlsc)
    (started,) = [a for a in answers if isinstance(a, WatchStarted)]
    assert running.watch_id == started.watch_id
    assert tlsc.scheduler._records[(tlsc.project, session)].watch is running


async def test_a_watch_start_suspended_across_aclose_starts_no_task(
    tlsc: _TlscRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    gate = _tlsr_gated_mode(tlsc, monkeypatch)
    start = asyncio.ensure_future(_tlsr_start(tlsc, session))
    await asyncio.sleep(0.05)
    await asyncio.wait_for(tlsc.scheduler.aclose(), 5)
    gate.set()
    assert await asyncio.wait_for(start, 5) == "not_live"
    assert tlsc.scheduler._watches == {}


# ---------------------------------------------------------------------------- 18


def _tlsr_team_fails(rig: _TlscRig, monkeypatch: pytest.MonkeyPatch, times: int) -> list[int]:
    """The record's team read raises its first `times` calls (a dropped connection)."""
    calls, real = [0], rig.scheduler._team_of

    async def team_of(record: Any) -> uuid.UUID:
        calls[0] += 1
        if calls[0] <= times:
            raise ConnectionError("pool timeout")
        return await real(record)

    monkeypatch.setattr(rig.scheduler, "_team_of", team_of)
    return calls


async def test_a_record_whose_step_fails_once_keeps_its_cadence(
    tlsc: _TlscRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    calls = _tlsr_team_fails(tlsc, monkeypatch, times=1)
    assert tlsc.scheduler.set_test_running(tlsc.project, session, True)
    await tlsc.clock.advance(12)
    assert calls[0] >= 2 and tlsc.calls(session).get("look", 0) >= 1
    record = tlsc.scheduler._records[(tlsc.project, session)]
    assert record.task is not None and not record.task.done()


async def test_a_record_whose_steps_keep_failing_is_still_dropped_when_its_session_ends(
    tlsc: _TlscRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    _tlsr_team_fails(tlsc, monkeypatch, times=10_000)
    assert tlsc.scheduler.set_test_running(tlsc.project, session, True)
    await tlsc.clock.advance(7)
    await tlsc.manager.stop(tlsc.project, session)
    await tlsc.clock.advance(3)
    assert (tlsc.project, session) not in tlsc.scheduler._records
    assert tlsc.guards.used(session) == 0 and tlsc.calls(session) == {}


# ---------------------------------------------------------------------------- 20


async def test_a_trigger_refused_in_flight_is_retried_once_a_tick_and_fires_after(
    tlsc: _TlscRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    asked = await tlsc.scheduler.look_now(
        tlsc.project, session, asker=tlsc.alice_id, team_id=tlsc.team_id, part_id=None,
        question=None, turn=None, turn_id=None, mode=SolMode.GUIDE,
    )  # fmt: skip
    assert asked.called
    await tlsc.clock.advance(6)  # the record's last look is older than its spacing
    held = tlsc.guards.admit(  # a person's look in flight on the session
        bucket=session, user_id=tlsc.alice_id, team_id=tlsc.team_id, scheduled=False
    )
    assert held is None
    admits, real = [0], tlsc.guards.admit

    def admit(**kwargs: Any) -> Any:
        admits[0] += 1
        return real(**kwargs)

    monkeypatch.setattr(tlsc.guards, "admit", admit)
    tlsc.scheduler.hear_change(
        tlsc.project, _tlsc_change("scene_change", tlsc.clock.utc()), tlsc.cam1
    )
    await _tlsc_eventually(lambda: admits[0] >= 1)
    await tlsc.clock.advance(3, step=0.1)
    assert 1 <= admits[0] <= 5  # once a tick, not ten times a second
    record = tlsc.scheduler._records[(tlsc.project, session)]
    assert record.pending is not None and record.pending.kind == "change"
    tlsc.guards.finish(bucket=session, result=LookResult("looked", "A bench.", None, 1, True))
    await tlsc.clock.advance(6)  # spacing from the look in flight, then it fires
    assert tlsc.calls(session) == {"look": 2} and record.pending is None


# ---------------------------------------------------------------------------- 19


@pytest.mark.parametrize("step_s", [-3600.0, 3600.0])
async def test_the_cadence_runs_on_the_monotonic_clock_when_the_wall_clock_steps(
    tlsc: _TlscRig, monkeypatch: pytest.MonkeyPatch, step_s: float
) -> None:
    session = await tlsc.started(tlsc.alice, tlsc.cam1)
    assert tlsc.scheduler.set_test_running(tlsc.project, session, True)
    stepped = timedelta(seconds=step_s)  # an NTP step, after the cadence was armed
    monkeypatch.setattr(tlsc.scheduler, "_now", lambda: tlsc.clock.utc() + stepped)
    await tlsc.clock.advance(16)  # looks 5, 10 and 15 s on, as without the step
    assert tlsc.calls(session) == {"look": 3}


# ---------------------------------------------------------------------------- 21


async def _tlsr_caps(rig: _TlscRig) -> list[tuple[uuid.UUID | None, Any]]:
    async with rig.maker() as db:
        rows = await db.scalars(
            select(DataEvent)
            .where(DataEvent.event_type == "rate_limit.exceeded")
            .order_by(DataEvent.created_at)
        )
        return [(row.user_id, row.payload["budget"]) for row in rows]


async def test_a_recordings_cap_is_said_once_a_bucket_and_hour(tlsc: _TlscRig) -> None:
    run, spent = uuid.uuid4(), LookResult("looked", "A bench.", None, 1, True)
    async with tlsc.maker() as db:
        await db.execute(
            update(User).where(User.id == tlsc.bob_id).values(data_collection_consent=True)
        )
        await db.commit()
    for asker in (tlsc.alice_id, tlsc.bob_id):  # each reader of the run has their own 40
        for _ in range(LOOK_SESSION_CAP):
            bucket = (run, asker)
            assert tlsc.guards.admit(
                bucket=bucket, user_id=asker, team_id=tlsc.team_id, scheduled=False
            ) is None  # fmt: skip
            tlsc.guards.finish(bucket=bucket, result=spent)

    async def look(asker: uuid.UUID) -> str:
        result = await tlsc.scheduler.look_recording(
            tlsc.project, run, asker=asker, team_id=tlsc.team_id, build=_TlscBuild("not_found"),
            after_raise=None, turn=None, turn_id=None, mode=SolMode.GUIDE,
        )  # fmt: skip
        return result.outcome

    assert [await look(tlsc.alice_id), await look(tlsc.bob_id)] == ["cap_reached"] * 2
    assert await look(tlsc.alice_id) == "cap_reached"
    budget = "bench_look_session"
    assert await _tlsr_caps(tlsc) == [(tlsc.alice_id, budget), (tlsc.bob_id, budget)]
    tlsc.clock.at += 3601  # an hour on: said again, once
    assert [await look(tlsc.alice_id), await look(tlsc.alice_id)] == ["cap_reached"] * 2
    assert await _tlsr_caps(tlsc) == [
        (tlsc.alice_id, budget), (tlsc.bob_id, budget), (tlsc.alice_id, budget)
    ]  # fmt: skip


async def test_the_cap_s_hour_runs_on_the_monotonic_clock_whatever_the_wall_clock_does(
    tlsc: _TlscRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, spent = uuid.uuid4(), LookResult("looked", "A bench.", None, 1, True)
    bucket = (run, tlsc.alice_id)
    for _ in range(LOOK_SESSION_CAP):
        tlsc.guards.admit(
            bucket=bucket, user_id=tlsc.alice_id, team_id=tlsc.team_id, scheduled=False
        )
        tlsc.guards.finish(bucket=bucket, result=spent)

    async def refused(step_h: float) -> int:
        stepped = timedelta(hours=step_h)
        monkeypatch.setattr(tlsc.scheduler, "_now", lambda: tlsc.clock.utc() + stepped)
        result = await tlsc.scheduler.look_recording(
            tlsc.project, run, asker=tlsc.alice_id, team_id=tlsc.team_id,
            build=_TlscBuild("not_found"), after_raise=None, turn=None, turn_id=None,
            mode=SolMode.GUIDE,
        )  # fmt: skip
        assert result.outcome == "cap_reached"
        return len(await _tlsr_caps(tlsc))

    assert await refused(0) == 1
    assert await refused(+2) == 1  # the wall clock jumps two hours: still the same hour
    tlsc.clock.at += 3601  # the monotonic hour passes while the wall clock steps back
    assert await refused(-2) == 2
