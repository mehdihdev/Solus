"""SOLUSDEV-330 P4 review round 3, U1.3: a lost-run close judges the heartbeat again under the
row lock (docs/api/bench-runs.md, "The final save").

A pin, a baseline or a regenerate reads the record without a lock, finds its last checkpoint
stale and closes it. When a checkpoint of the process that holds it lands between that read and
the lock, the locked read sees it fresh: the route answers 409 `run_active` and closes nothing.
An explicit Stop keeps its own rule and closes the record however fresh.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import run_recording_service
from solus_api.models import GraphEntity, User, utcnow
from solus_api.services.solus_graph import lock_project
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _team
from test_run_file_routes import _trf_code, _trf_recorded, _TrfRun
from test_run_lost_heartbeat import _tlh_stops, stale_checkpoint


def _trj_checkpointed(
    db: AsyncSession, run_id: uuid.UUID
) -> Callable[[AsyncSession, uuid.UUID], Awaitable[None]]:
    """`lock_project` once the holding process's checkpoint committed: after the unlocked read."""

    async def checkpoint_then_lock(session: AsyncSession, project_id: uuid.UUID) -> None:
        stamp = update(GraphEntity).where(GraphEntity.id == run_id).values(updated_at=utcnow())
        await db.execute(stamp)
        await db.commit()
        await lock_project(session, project_id)

    return checkpoint_then_lock


async def _trj_lost(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    headers: tuple[dict[str, str], dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> _TrfRun:
    """Alice's running run with a stale checkpoint, whose holder checkpoints before the lock."""
    team = await _team(client, *headers)
    await db.execute(update(User).values(data_collection_consent=True))
    run = await _trf_recorded(db, app, team, segments=1, running=True)
    await stale_checkpoint(db, run.run)
    monkeypatch.setattr(run_recording_service, "lock_project", _trj_checkpointed(db, run.run))
    return run


@pytest.mark.parametrize("route", ["pin", "baseline", "narrate"])
async def test_a_checkpoint_landing_before_the_lock_answers_run_active_and_closes_nothing(
    route: str,
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = await _trj_lost(client, app, db, (alice_headers, bob_headers), monkeypatch)

    answer = await client.post(run.url(route), headers=alice_headers)

    assert _trf_code(answer) == (409, "run_active")
    stored = await db.get(GraphEntity, run.run, populate_existing=True)
    assert stored is not None and stored.attrs["summary"]["status"] == "running"
    assert not {"pinned", "baseline", "write_up"} & set(stored.attrs)
    assert await _tlh_stops(db, run.run) == []


async def test_an_explicit_stop_closes_the_record_however_fresh_its_checkpoint(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = await _trj_lost(client, app, db, (alice_headers, bob_headers), monkeypatch)

    stopped = await client.post(run.url("stop"), headers=alice_headers)

    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["data"]["status"] == "interrupted"
    assert await _tlh_stops(db, run.run) == [{"run_id": str(run.run), "status": "interrupted"}]
