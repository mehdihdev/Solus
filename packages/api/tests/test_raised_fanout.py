"""SOLUSDEV-326 P8-T5 — the on_raised fan-out (`livebench/findings/raised_fanout.py`): the
narrator still hears first, a routine listens per (project, robot), and `severe_ids` keeps
warning-or-worse."""

from __future__ import annotations

import uuid
from typing import Any

from fixtures.fake_arm import FakeArm
from solus_api.checkers.interface import Severity
from solus_api.graph.findings import FindingSpec, raise_finding
from solus_api.livebench.findings.raised_fanout import RaisedFanout, severe_ids
from solus_api.livebench.sessions import SessionView
from solus_api.models import Domain
from sqlalchemy.ext.asyncio import AsyncEngine
from test_window_evaluator import _arm, _maker


def _fanout_session(project: uuid.UUID, robot: uuid.UUID) -> SessionView:
    return SessionView(
        project_id=project,
        session_id=uuid.uuid4(),
        robot_entity_id=robot,
        owner_user_id=None,
        parts={},
    )


class _RecordingListener:
    def __init__(self, log: list[Any] | None = None, name: str = "") -> None:
        self.log = log if log is not None else []
        self.name = name

    async def __call__(self, robot_id: uuid.UUID, ids: list[uuid.UUID]) -> None:
        self.log.append((self.name, robot_id, ids))


async def test_narrator_called_first_and_once() -> None:
    fan: RaisedFanout = RaisedFanout()
    log: list[Any] = []
    project, robot, fid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fan.listen(project, robot, _RecordingListener(log, "listener"))
    first = _RecordingListener(log, "first")
    await fan.combined(first, _fanout_session(project, robot))(robot, [fid])
    assert log == [("first", robot, [fid]), ("listener", robot, [fid])]


async def test_without_first_listeners_still_hear() -> None:
    fan: RaisedFanout = RaisedFanout()
    log: list[Any] = []
    project, robot = uuid.uuid4(), uuid.uuid4()
    fan.listen(project, robot, _RecordingListener(log))
    await fan.combined(None, _fanout_session(project, robot))(robot, [])
    assert len(log) == 1


async def test_per_robot_and_per_project_only() -> None:
    fan: RaisedFanout = RaisedFanout()
    log: list[Any] = []
    project, robot, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    fan.listen(project, robot, _RecordingListener(log, "mine"))
    fan.listen(uuid.uuid4(), robot, _RecordingListener(log, "other-project"))
    fan.listen(project, other, _RecordingListener(log, "other-robot"))
    await fan.combined(None, _fanout_session(project, robot))(robot, [uuid.uuid4()])
    assert [name for name, *_ in log] == ["mine"]


async def test_unsubscribe_stops_hearing_and_is_idempotent() -> None:
    fan: RaisedFanout = RaisedFanout()
    log: list[Any] = []
    project, robot = uuid.uuid4(), uuid.uuid4()
    off = fan.listen(project, robot, _RecordingListener(log))
    off()
    off()
    await fan.combined(None, _fanout_session(project, robot))(robot, [uuid.uuid4()])
    assert log == []


async def test_raising_listener_or_first_does_not_stop_others() -> None:
    fan: RaisedFanout = RaisedFanout()
    log: list[Any] = []
    project, robot = uuid.uuid4(), uuid.uuid4()

    async def boom(robot_id: uuid.UUID, ids: list[uuid.UUID]) -> None:
        raise RuntimeError("nope")

    fan.listen(project, robot, boom)
    fan.listen(project, robot, _RecordingListener(log, "after"))
    await fan.combined(boom, _fanout_session(project, robot))(robot, [uuid.uuid4()])
    assert [name for name, *_ in log] == ["after"]


async def test_listener_may_unsubscribe_while_notified() -> None:
    fan: RaisedFanout = RaisedFanout()
    log: list[Any] = []
    project, robot = uuid.uuid4(), uuid.uuid4()
    offs: list[Any] = []

    async def once(robot_id: uuid.UUID, ids: list[uuid.UUID]) -> None:
        offs[0]()

    offs.append(fan.listen(project, robot, once))
    fan.listen(project, robot, _RecordingListener(log, "second"))
    await fan.combined(None, _fanout_session(project, robot))(robot, [])
    assert len(log) == 1


def _finding_spec(arm: FakeArm, severity: Severity, rule: str) -> FindingSpec:
    return FindingSpec(
        rule_id=rule,
        severity=severity,
        source="observer",
        headline=rule,
        subjects=[arm.parts[0]],
        domain=Domain.ELECTRICAL,
    )


async def test_severe_ids_keeps_warning_and_critical_only_in_project(
    engine: AsyncEngine,
) -> None:
    maker = _maker(engine)
    project, arm = await _arm(maker)
    other, other_arm = await _arm(maker)
    async with maker() as db:
        rows = {
            sev: await raise_finding(db, project, _finding_spec(arm, sev, f"r_{sev.value}"))
            for sev in Severity
        }
        foreign = await raise_finding(db, other, _finding_spec(other_arm, Severity.CRITICAL, "r_x"))
        await db.commit()
    ids = [row.id for row in rows.values()] + [foreign.id, uuid.uuid4()]
    got = await severe_ids(maker, project, ids)
    assert got == {rows[Severity.WARNING].id, rows[Severity.CRITICAL].id}
    assert await severe_ids(maker, project, []) == set()
