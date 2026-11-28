"""SOLUSDEV-330 P4 review round 5, X1.1 (docs/api/bench-runs.md, "Full-rate recording", the
writer bullet): one lock order, the project, then the record.

A checkpoint that is not final takes a KEY SHARE lock on its project row before it locks its
record, so the manifest's artifact row (whose foreign key needs that lock) never waits for a
project lock while the record is held. An Add or Remove from graph takes the project, then the
record: the two cannot deadlock. Checkpoints of different runs do not serialise.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Collection
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import store
from solus_api.livebench.runs.capture import checkpoint_project_lock
from solus_api.models import GraphEntity
from solus_api.services.solus_graph import lock_project
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_run_capture_v3 import _tcv_feed, _tcv_manager, _tcv_record, _tcv_start
from test_run_recording_service import _RrsRig
from test_run_recording_service import rig as rig

#: long enough that only the test's own `persist` checkpoints
_TCLO_NEVER = 3600.0
#: more than Postgres's deadlock_timeout (1 s): a deadlock is reported within it
_TCLO_SETTLE = 1.5
#: how long a session of the lock test waits for a row lock before Postgres refuses it
_TCLO_LOCK_WAIT = "SET LOCAL lock_timeout = '400ms'"


class _TcloGatedRuns:
    """`store.robot_runs` held at `gate` until released: an Add that holds the project's lock
    and has not yet asked for the record's."""

    def __init__(self) -> None:
        self.real = store.robot_runs
        self.entered, self.gate = asyncio.Event(), asyncio.Event()

    async def __call__(
        self,
        session: AsyncSession,
        project_id: uuid.UUID,
        robot_id: uuid.UUID,
        *,
        together: Collection[uuid.UUID] = (),
    ) -> list[GraphEntity]:
        self.entered.set()
        await self.gate.wait()
        return await self.real(session, project_id, robot_id, together=together)


async def test_a_checkpoint_beside_an_add_to_graph_neither_deadlocks_nor_ends_the_recording(
    rig: _RrsRig,
    db: AsyncSession,
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = _tcv_manager(rig, tmp_path / "spool", every=_TCLO_NEVER)
    run, session_id = await _tcv_start(rig, db, manager)
    _tcv_feed(manager, rig, session_id, 3)
    capture = manager.active[run.id]
    recorder = capture.recorder
    assert recorder is not None and recorder._writer is not None and run.subject is not None
    before = (await _tcv_record(db, run.id)).attrs["checkpoint_id"]
    gated = _TcloGatedRuns()
    monkeypatch.setattr(store, "robot_runs", gated)
    url = rig.team.url("hardware", "entities", str(run.subject.root_id), "graph")

    adding = asyncio.create_task(client.put(url, json={"in_graph": True}, headers=alice_headers))
    await asyncio.wait_for(gated.entered.wait(), timeout=10)  # the Add holds the project's lock
    checkpoint = asyncio.create_task(manager.persist(capture, final=False))
    await asyncio.sleep(_TCLO_SETTLE)  # the checkpoint goes as far as the locks let it
    gated.gate.set()  # the Add now asks for the record's lock
    added, saved = await asyncio.wait_for(
        asyncio.gather(adding, checkpoint, return_exceptions=True), timeout=30
    )

    assert not isinstance(added, BaseException), repr(added)
    assert not isinstance(saved, BaseException), repr(saved)
    assert added.status_code == 200, added.text
    assert saved.status == "running"
    assert manager.contains(run.id) and manager.active[run.id] is capture
    assert recorder._writer is not None and recorder._writer._thread.is_alive()
    assert (await _tcv_record(db, run.id)).attrs["checkpoint_id"] != before
    await manager.aclose()


async def test_a_checkpoints_project_lock_is_for_key_share(engine: AsyncEngine) -> None:
    """Review round 6: `with_for_update(key_share=True)` alone renders FOR NO KEY UPDATE, which
    conflicts with itself, so checkpoints of different runs would queue on the project row."""
    statement = checkpoint_project_lock(uuid.uuid4()).compile(dialect=engine.dialect)

    assert str(statement).rstrip().endswith("FOR KEY SHARE")


async def test_two_checkpoints_share_the_project_row_and_a_project_lock_waits_for_both(
    rig: _RrsRig,
) -> None:
    """KEY SHARE never waits for KEY SHARE (two runs' checkpoints); the project lock of an Add or
    Remove from graph and of a final save (FOR UPDATE) waits until both have let go."""
    project = rig.project
    async with rig.maker() as first, rig.maker() as second, rig.maker() as third:
        for session in (first, second):  # two checkpoints of two runs: neither waits
            await session.execute(text(_TCLO_LOCK_WAIT))
            assert await session.scalar(checkpoint_project_lock(project)) == project
        await third.execute(text(_TCLO_LOCK_WAIT))
        with pytest.raises(DBAPIError, match="lock timeout"):
            await lock_project(third, project)
        await third.rollback()
        await first.rollback()
        await second.rollback()
        await third.execute(text(_TCLO_LOCK_WAIT))
        await lock_project(third, project)  # granted once both checkpoints let go
        await third.rollback()
