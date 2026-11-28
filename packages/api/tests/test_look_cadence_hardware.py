"""SOLUSDEV-330 (fix lane W2): through the real callers, a hardware test's start arms the 5 s
cadence on the tester's own camera session of the robot, and its judge disarms it.

The rig of `test_sim_test_hardware_judge.py` (`jb`: the session manager fake, the store real),
with a REAL `LookScheduler` as `deps.looks`, attached to that manager and to a media registry
fake that holds one camera session's connection. The scheduler's clock never moves, so no look
fires: the caller is a double that records any call (none is made)."""

# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from hardware_host_rig import hc_identity, hc_room
from solus_api.agent.tools.tool import ToolException
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.livebench.bench_subject_types import BenchSubject
from solus_api.livebench.local_media import LOCAL_MEDIA
from solus_api.livebench.looks.look_guards import LookGuards
from solus_api.livebench.looks.look_scheduler import LookScheduler
from solus_api.livebench.looks.still_broker import StillBroker
from solus_api.models import utcnow
from test_look_scheduler import _TlscClock
from test_sim_test_hardware import spies, tsth_session, tsth_start, tsth_stored
from test_sim_test_hardware_judge import TshjBench, TshjTime, jb, tshj_judge, tshj_reason
from test_sim_test_hardware_judge import tshj_started as _tlch_started


class _TlchMedia:
    """The media registry as the scheduler reads it: one open connection per camera session."""

    def __init__(self) -> None:
        self.conns: dict[uuid.UUID, Any] = {}

    def get(self, project_id: uuid.UUID, session_id: uuid.UUID) -> Any:
        return self.conns.get(session_id)


def _tlch_camera(jb: TshjBench, media: _TlchMedia, owner: uuid.UUID) -> uuid.UUID:
    """`owner`'s live camera session of the test's robot: a `local_media` session, its camera."""
    camera = uuid.uuid4()
    subject = BenchSubject(kind="robot", root_id=jb.b.robot.id, name="cam", part_ids=[camera])
    made = tsth_session(jb.b.robot.id, f"media:{owner}").model_copy(
        update={"provider": LOCAL_MEDIA, "subject": subject}
    )
    jb.b.manager.add(made, owner)
    media.conns[made.id] = SimpleNamespace(cameras={camera: "usb:CAM"}, closed=False)
    return uuid.UUID(str(made.id))


def _tlch_scheduler(
    jb: TshjBench, media: _TlchMedia, caller: Mock, wall: datetime | None = None
) -> LookScheduler:
    """`wall`: the scheduler's wall clock, held (an arm's `until` is read against it)."""
    clock = _TlscClock()
    scheduler = LookScheduler(
        cast(Any, caller), jb.b.maker, InMemoryTelemetryBuffer(), LookGuards(now=clock.mono),
        now=clock.utc if wall is None else (lambda: wall), sleep=clock.sleep,
    )  # fmt: skip
    scheduler.attach(
        manager=cast(Any, jb.b.manager), media=cast(Any, media), broker=StillBroker(),
        artifacts=None, captures=None,
    )  # fmt: skip
    jb.b.looks = cast(Any, scheduler)
    return scheduler


def _tlch_running(scheduler: LookScheduler, jb: TshjBench, session: uuid.UUID) -> bool:
    status = scheduler.status(jb.project, session)
    assert status is not None
    return status.test_running


async def test_the_start_arms_the_testers_camera_session_and_the_judge_disarms_it(
    jb: TshjBench,
) -> None:
    media, caller = _TlchMedia(), Mock()
    scheduler = _tlch_scheduler(jb, media, caller)
    camera = _tlch_camera(jb, media, jb.b.w.owner.id)
    try:
        entry, _ = await _tlch_started(jb, at=utcnow() - timedelta(seconds=60))
        assert _tlch_running(scheduler, jb, camera)
        assert scheduler.status(jb.project, jb.b.session.id) is None  # the bus session: none
        answer = await tshj_judge(jb, entry, TshjTime())
        assert tshj_reason(answer) == ("not_judged", "not_started")
        assert not _tlch_running(scheduler, jb, camera)
    finally:
        await scheduler.aclose()
    assert caller.mock_calls == []  # no model call


async def test_a_teammates_camera_session_of_the_robot_is_never_armed(jb: TshjBench) -> None:
    media, caller = _TlchMedia(), Mock()
    scheduler = _tlch_scheduler(jb, media, caller)
    theirs = _tlch_camera(jb, media, jb.b.w.mate.id)
    try:
        await _tlch_started(jb, at=utcnow() - timedelta(seconds=60))
        assert not _tlch_running(scheduler, jb, theirs)
        assert (jb.project, theirs) not in scheduler._records
    finally:
        await scheduler.aclose()
    assert caller.mock_calls == []


# --- W3 (P9H review round 2, findings 3 and 6): the arm's end and a teammate's take-over ---
async def test_the_start_arms_with_the_marks_expiry_as_the_end(
    jb: TshjBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    media, caller = _TlchMedia(), Mock()
    scheduler = _tlch_scheduler(jb, media, caller)
    camera = _tlch_camera(jb, media, jb.b.w.owner.id)
    seen: list[tuple[uuid.UUID, bool, datetime | None]] = []
    real = scheduler.set_test_running

    def spy(
        project: uuid.UUID, session: uuid.UUID, on: bool, until: datetime | None = None
    ) -> bool:
        seen.append((session, on, until))
        return real(project, session, on, until)

    monkeypatch.setattr(scheduler, "set_test_running", spy)
    try:
        entry, _ = await _tlch_started(jb, at=utcnow() - timedelta(seconds=60))
        running = (await tsth_stored(jb.b, entry)).running
        assert running is not None
        assert seen == [(jb.b.session.id, True, running.expires_at)]
        assert _tlch_running(scheduler, jb, camera)
    finally:
        await scheduler.aclose()
    assert caller.mock_calls == []


async def test_a_teammates_take_over_of_the_expired_mark_disarms_the_starters_camera(
    jb: TshjBench,
) -> None:
    started_at = utcnow() - timedelta(hours=1)
    media, caller = _TlchMedia(), Mock()
    scheduler = _tlch_scheduler(jb, media, caller, wall=started_at)  # its `until` 305 s ahead
    camera = _tlch_camera(jb, media, jb.b.w.owner.id)
    try:
        entry, _ = await _tlch_started(jb, at=started_at)
        assert _tlch_running(scheduler, jb, camera)
        with pytest.raises(ToolException):  # the mate has no session of the robot: refused
            await tsth_start(jb.b, entry, user=jb.b.w.mate)  # after step 5, the take-over
        result = (await tsth_stored(jb.b, entry)).last_result
        assert result is not None and result.reason == "not_finished"
        assert not _tlch_running(scheduler, jb, camera)
    finally:
        await scheduler.aclose()
    assert caller.mock_calls == []
