"""SOLUSDEV-330 P6-03: `SessionView` lives in `livebench/session_view_types.py` (moved whole out of
`sessions.py`, which still answers it) and gains `recorded`: a recording judged offline
(`recordings/recording_judge.py`) says so in every finding it raises (`evidence.recorded`), as a
simulated session says `sim`. The first three tests need no database; the last runs one real
evaluator tick over the fake arm with the real rules and the real `raise_finding`."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Final

from fixtures.fake_arm import seed_fake_arm
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.graph import kinds
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.livebench import session_view_types, sessions
from solus_api.livebench.bench_router import BenchEventRing
from solus_api.livebench.findings.envelopes import EnvelopeCache
from solus_api.livebench.findings.rules import SIGNAL_RULES
from solus_api.livebench.findings.window_evaluator import WindowEvaluator
from solus_api.livebench.session_view_types import SessionView
from solus_api.models import GraphEntity
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_solus_layer import _project

#: Event time: a recording's epoch, two days before the evaluator's wall clock.
_TSVT_T0: Final = datetime(2026, 10, 25, tzinfo=UTC)
_TSVT_WALL: Final = datetime(2026, 10, 27, 12, tzinfo=UTC)
_TSVT_HZ: Final = 20.0
_TSVT_CHANNEL: Final = "servo3.position"
Maker = async_sessionmaker[AsyncSession]


def _tsvt_view(*, recorded: bool = False) -> SessionView:
    return SessionView(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), None, {}, recorded=recorded)


def test_the_view_from_sessions_is_the_moved_class() -> None:
    assert sessions.SessionView is session_view_types.SessionView


def test_a_view_is_not_recorded_unless_it_says_so() -> None:
    view = SessionView(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), None, {})
    assert (view.recorded, view.sim) == (False, False)
    assert _tsvt_view(recorded=True).recorded is True


def test_root_of_answers_the_mapped_root_else_the_declared_one() -> None:
    robot, part, lone = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    view = SessionView(uuid.uuid4(), uuid.uuid4(), robot, None, {}, roots={lone: lone})
    assert (view.root_of(lone), view.root_of(part)) == (lone, robot)


async def _tsvt_feed(buffer: InMemoryTelemetryBuffer, project: uuid.UUID, part: uuid.UUID) -> None:
    """Servo 3 reading 170 deg for 1.5 s, past its configured 150 deg position limit."""
    for index in range(30):
        at = _TSVT_T0 + timedelta(seconds=index / _TSVT_HZ)
        await buffer.append(project, part, _TSVT_CHANNEL, at, 170.0, unit="deg")


async def _tsvt_raised(maker: Maker, view: SessionView) -> list[GraphEntity]:
    """The view's findings: the rows whose evidence names its session."""
    async with maker() as db:
        rows = await db.scalars(
            select(GraphEntity).where(
                GraphEntity.project_id == view.project_id,
                GraphEntity.kind == kinds.FINDING,
                GraphEntity.deleted_at.is_(None),
            )
        )
        return [r for r in rows if r.attrs["evidence"]["session_id"] == str(view.session_id)]


async def test_a_recorded_view_says_so_in_its_findings_and_a_live_one_does_not(
    engine: AsyncEngine,
) -> None:
    """One tick each over the same samples past the position limit: the recorded view's finding
    carries `recorded: true`, the live view's has no `recorded` key, and a sim view still writes
    `sim` (and no `recorded`)."""
    maker = async_sessionmaker(engine, expire_on_commit=False)
    project = await _project(maker)
    async with maker() as db:
        arm = await seed_fake_arm(db, project, user_id=None)
        await db.commit()
    servo = arm.parts[2]
    buffer = InMemoryTelemetryBuffer(capacity=4096)
    await _tsvt_feed(buffer, project, servo)
    said: dict[tuple[bool, bool], dict[str, object]] = {}

    for recorded, sim in ((True, False), (False, False), (False, True)):
        parts = {servo: {_TSVT_CHANNEL: _TSVT_T0}}
        view = SessionView(
            project, uuid.uuid4(), arm.robot, None, parts, sim=sim, recorded=recorded
        )
        evaluator = WindowEvaluator(
            buffer,
            maker,
            EnvelopeCache(InMemoryCacheStore()),
            SIGNAL_RULES,
            BenchEventRing(),
            cpu_budget_ms=1e9,
            cpu_budget_ms_per_part=1e9,
            now=lambda: _TSVT_WALL,
        )

        raised = await evaluator.tick(view)

        (row,) = await _tsvt_raised(maker, view)
        assert (row.attrs["rule_id"], raised) == ("sensor_out_of_range", [row.id])
        said[(recorded, sim)] = row.attrs["evidence"]

    assert said[(True, False)]["recorded"] is True and "sim" not in said[(True, False)]
    assert "recorded" not in said[(False, False)] and "sim" not in said[(False, False)]
    assert said[(False, True)]["sim"] is True and "recorded" not in said[(False, True)]
