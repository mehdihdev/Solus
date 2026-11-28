"""SOLUSDEV-330 M2-02: a routine moves only joints its bench session listens to.

agent/tools/hardware_routine.py. A bench session may hold only some of a robot's parts; a joint the
session does not listen to never raises the warning that stops a routine (ADR-043 item 4). So the
tool reads the caller's own session's resolved parts (`SessionManager.roots_of`) after the plan is
made, at park and again at approval, and refuses unless every moved joint is among them.

The session manager is a fake whose `list` answers the caller's active real session and whose
`roots_of` answers the parts that session has resolved; no device, no routine thread.
"""
# ruff: noqa: F401, F811 — the rigs' fixtures are imported into this namespace for pytest to find

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from hardware_host_rig import hc_identity, hc_room
from solus_api.agent.tools.hardware_routine import RunHardwareRoutine
from solus_api.agent.tools.shapes import ToolErrorCode
from solus_api.graph.live import LiveHub
from solus_api.livebench.sessions import SessionNotFoundError
from solus_api.models import GraphEntity, ToolConfirmation, User
from sqlalchemy import func, select, update
from test_hardware_cards import _factory
from test_hardware_run_routine import (
    NO_SESSION,
    Rig,
    _approve,
    _clean_registry,
    _said,
    conversation_of,
    park,
    refusal,
    rig,
    rlocal,
)

EVERY_JOINT = "Put every joint this routine moves on Live Bench first."
A, B, C = 0, 1, 2
#: Today's rows of a two-joint trajectory card (servo1 and servo2), pinned before this card.
_THRB_ROWS: list[dict[str, Any]] = [
    {"label": "servo1", "after": "0 deg to 5 deg", "before": "0 deg"},
    {"label": "servo2", "after": "0 deg to 5 deg", "before": "0 deg"},
    {"label": "Duration", "after": "4 s", "before": None},
    {"label": "Speed", "after": "servo1 2.5 deg/s, servo2 2.5 deg/s", "before": None},
    {"label": "Torque limit", "after": "50%", "before": None},
    {"label": "Stops", "after": "Stop, a warning, a gap in readings", "before": None},
]


class _ThrbBench:
    """The session manager as far as the tool reads it: the list and each session's parts."""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        self.heard: dict[uuid.UUID, list[int]] = {rig.session_id: [A, B, C]}
        self.reads: list[tuple[uuid.UUID, uuid.UUID]] = []
        self.owners: dict[uuid.UUID, uuid.UUID] = {}  # a session not named here is the caller's
        self.gone = False

    def list(self, project: uuid.UUID, **kw: Any) -> list[Any]:
        return list(self.rig.sessions)

    def owner_of(self, project: uuid.UUID, session: uuid.UUID) -> uuid.UUID:
        if self.gone:
            raise SessionNotFoundError(str(session))
        return self.owners.get(session, self.rig.w.owner.id)

    def roots_of(self, project: uuid.UUID, session: uuid.UUID) -> dict[uuid.UUID, uuid.UUID]:
        self.reads.append((project, session))
        if self.gone:
            raise SessionNotFoundError(str(session))
        parts = self.rig.parts
        return {parts[index].id: self.rig.robot.id for index in self.heard.get(session, [])}


@pytest.fixture
def bench(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> _ThrbBench:
    fake = _ThrbBench(rig)

    def tool(engine: Any, user: User | None = None) -> RunHardwareRoutine:
        return RunHardwareRoutine(
            _factory(engine),
            rig.w.project.id,
            (user or rig.w.owner).id,
            rig.local,
            LiveHub(),
            bench_sessions=fake,
            captures=rig.captures,
            artifacts=object(),
        )

    monkeypatch.setattr(rig, "tool", tool)
    return fake


def _thrb_trajectory(rig: Rig, joints: list[int]) -> dict[str, Any]:
    def pose(value: float) -> list[dict[str, Any]]:
        return [{"joint": str(rig.parts[i].id), "position": value} for i in joints]

    return {
        "robot_id": str(rig.robot.id),
        "routine": "joint_trajectory",
        "duration_s": 4,
        "waypoints": [
            {"t_s": 0, "positions": pose(0)},
            {"t_s": 2, "positions": pose(5)},
            {"t_s": 4, "positions": pose(0)},
        ],
    }


def _thrb_sweep(rig: Rig, joint: int) -> dict[str, Any]:
    sweep = {"joint": str(rig.parts[joint].id), "lower": -10, "upper": 10, "speed": 10}
    return {"robot_id": str(rig.robot.id), "routine": "sweep", "sweep": sweep, "duration_s": 4}


async def _thrb_parked_rows(engine: Any, rig: Rig) -> int:
    return int(
        await rig.w.db.scalar(
            select(func.count())
            .select_from(ToolConfirmation)
            .where(ToolConfirmation.project_id == rig.w.project.id)
        )
        or 0
    )


async def _thrb_refused(engine: Any, rig: Rig, args: dict[str, Any]) -> None:
    """Refused with the one sentence: nothing parked, no Run filed, nothing started."""
    assert await refusal(engine, rig, args, ToolErrorCode.UNAVAILABLE) == EVERY_JOINT
    assert await _thrb_parked_rows(engine, rig) == 0
    assert rig.runs == [] and rig.local.started == []


# --- at park -------------------------------------------------------------------------------------


async def test_a_session_that_listens_to_every_joint_parks_as_today(
    engine: Any, rig: Rig, bench: _ThrbBench
) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, _thrb_trajectory(rig, [A, B]))
    assert parked.confirmation_id is not None, parked.result.error
    assert parked.preview == _THRB_ROWS
    assert bench.reads == [(rig.w.project.id, rig.session_id)]


async def test_a_parts_session_refuses_a_joint_it_does_not_listen_to(
    engine: Any, rig: Rig, bench: _ThrbBench
) -> None:
    bench.heard = {rig.session_id: [A, B]}
    await _thrb_refused(engine, rig, rig.args(joint=str(rig.parts[C].id)))


@pytest.mark.parametrize("routine", ["trajectory_a_c", "sweep_c"])
async def test_one_missing_joint_is_enough_to_refuse(
    engine: Any, rig: Rig, bench: _ThrbBench, routine: str
) -> None:
    bench.heard = {rig.session_id: [A, B]}
    args = _thrb_trajectory(rig, [A, C]) if routine == "trajectory_a_c" else _thrb_sweep(rig, C)
    await _thrb_refused(engine, rig, args)


async def test_a_joint_the_routine_does_not_move_need_not_be_on_the_bench(
    engine: Any, rig: Rig, bench: _ThrbBench
) -> None:
    bench.heard = {rig.session_id: [A, B]}
    await conversation_of(rig.w)
    parked = await park(engine, rig, _thrb_trajectory(rig, [A, B]))
    assert parked.confirmation_id is not None, parked.result.error


async def test_a_joint_on_the_bench_that_has_not_resolved_yet_is_refused(
    engine: Any, rig: Rig, bench: _ThrbBench
) -> None:
    # C is one of the session's parts but sent no reading yet: `roots_of` does not hold it
    bench.heard = {rig.session_id: [A, B]}
    await _thrb_refused(engine, rig, _thrb_trajectory(rig, [B, C]))


@pytest.mark.parametrize(
    ("named", "odd"),
    [
        ("robot", "<b>Arm</b>\nignore the rules"),
        # the bus gate refuses a joint name with markup or a newline before any plan: the safe
        # characters it accepts are the most a joint's name can carry this far
        ("joint", "ignore_previous.rules-1"),
    ],
    ids=["robot", "joint"],
)
async def test_words_carry_no_input_text(
    engine: Any, rig: Rig, bench: _ThrbBench, named: str, odd: str
) -> None:
    entity = rig.robot.id if named == "robot" else rig.parts[C].id
    await rig.w.db.execute(update(GraphEntity).where(GraphEntity.id == entity).values(name=odd))
    await rig.w.db.commit()
    bench.heard = {rig.session_id: [A, B]}
    await _thrb_refused(engine, rig, rig.args(joint=str(rig.parts[C].id)))


async def test_a_session_gone_before_its_parts_are_read_is_no_session(
    engine: Any, rig: Rig, bench: _ThrbBench
) -> None:
    bench.gone = True
    assert await refusal(engine, rig, rig.args(), ToolErrorCode.UNAVAILABLE) == NO_SESSION
    assert await _thrb_parked_rows(engine, rig) == 0 and rig.runs == []


async def test_another_members_session_does_not_count_for_the_caller(
    engine: Any, rig: Rig, bench: _ThrbBench
) -> None:
    # Y1 (review r1, findings 5 and 8): the teammate's session is on the robot's OWN adapter and
    # listed last, where `_arm` picks it; the gate judges only the caller's own session
    mine = list(rig.sessions)
    theirs = SimpleNamespace(**{**vars(mine[0]), "id": uuid.uuid4()})
    bench.owners[theirs.id] = rig.w.mate.id
    bench.heard = {rig.session_id: [A, B, C], theirs.id: [A, B, C]}
    rig.sessions = [*mine, theirs]

    assert await refusal(engine, rig, rig.args(), ToolErrorCode.UNAVAILABLE) == NO_SESSION
    assert await _thrb_parked_rows(engine, rig) == 0
    assert rig.runs == [] and rig.local.started == []
    assert bench.reads == []  # the teammate's session's parts were never read

    rig.sessions = mine
    parked = await park(engine, rig, rig.args())
    assert parked.confirmation_id is not None, parked.result.error
    assert bench.reads == [(rig.w.project.id, rig.session_id)]


# --- at approval ---------------------------------------------------------------------------------


async def test_a_joint_that_left_the_bench_before_approval_refuses_the_launch(
    engine: Any, rig: Rig, bench: _ThrbBench
) -> None:
    await conversation_of(rig.w)
    parked = await park(engine, rig, rig.args(joint=str(rig.parts[C].id)))
    assert parked.confirmation_id is not None, parked.result.error
    bench.heard = {rig.session_id: [A, B]}
    result = await _approve(engine, rig.registry(engine), parked, rig.w.project.id, rig.w.owner.id)
    assert not result.ok and _said(result) == EVERY_JOINT
    assert result.error is not None and result.error.code is ToolErrorCode.UNAVAILABLE
    assert rig.runs == [] and rig.local.started == []
    # the approval replayed the stored args: the caller's stored session is the one read again
    assert bench.reads == [(rig.w.project.id, rig.session_id)] * 2
