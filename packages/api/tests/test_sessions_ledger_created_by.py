"""SOLUSDEV-330 P9-06 — the ledger's record answers `created_by` (`simulation/sessions_ledger.py`).

The table always stored who started or attached a session; the record now answers it, so a test
run (P9-11) can tell the caller's own session from a teammate's. Nothing about ownership moves.
"""

from __future__ import annotations

import uuid

from solus_api.models import Project, Team, User
from solus_api.simulation.sessions_ledger import SessionsLedger
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

PROVIDER = "provider-a"


async def _tslcb_setup(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    team = Team(name="ledger-created-by")
    user = User(supabase_user_id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test")
    db.add_all([team, user])
    await db.flush()
    project = Project(team_id=team.id, name="ledger-created-by")
    db.add(project)
    await db.commit()
    return project.id, user.id


def _tslcb_ledger(engine: AsyncEngine) -> SessionsLedger:
    return SessionsLedger(async_sessionmaker(engine, expire_on_commit=False))


async def test_owned_start_and_running_answer_created_by(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    project_id, user_id = await _tslcb_setup(db)
    ledger = _tslcb_ledger(engine)

    owned = await ledger.record_owned_start(
        project_id=project_id,
        provider=PROVIDER,
        session_id="s-owned",
        call_id="call-1",
        scene_ref=None,
        created_by=user_id,
    )

    assert owned.created_by == user_id and owned.owner == "sol"
    running = await ledger.running(project_id=project_id)
    assert [(r.session_id, r.created_by) for r in running] == [("s-owned", user_id)]


async def test_attached_answers_created_by(db: AsyncSession, engine: AsyncEngine) -> None:
    project_id, user_id = await _tslcb_setup(db)
    ledger = _tslcb_ledger(engine)

    attached = await ledger.record_attached(
        project_id=project_id,
        provider=PROVIDER,
        session_id="s-attached",
        scene_ref="worlds/empty",
        created_by=user_id,
    )
    again = await ledger.record_attached(
        project_id=project_id,
        provider=PROVIDER,
        session_id="s-attached",
        scene_ref=None,
        created_by=None,
    )

    assert attached.created_by == user_id and attached.owner == "user"
    assert again.created_by == user_id  # an attach to a live id returns its row as it is
    assert [r.created_by for r in await ledger.running(project_id=project_id)] == [user_id]


async def test_a_row_written_without_created_by_reads_none(
    db: AsyncSession, engine: AsyncEngine
) -> None:
    project_id, _ = await _tslcb_setup(db)
    ledger = _tslcb_ledger(engine)

    owned = await ledger.record_owned_start(
        project_id=project_id,
        provider=PROVIDER,
        session_id="s-none",
        call_id=None,
        scene_ref=None,
        created_by=None,
    )

    assert owned.created_by is None
    assert [r.created_by for r in await ledger.running(project_id=project_id)] == [None]
