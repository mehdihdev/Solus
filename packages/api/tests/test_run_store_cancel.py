"""SOLUSDEV-330 P6 review round 3, finding 4: a cancellation inside a run's save.

A save stores the new manifest's bytes first, then adds their row, locks, reads the subject's
flags and commits. A cancellation at any of those awaits (the failed mark's 30 s bound, a job
cancel) leaves no blob without a row: the bytes are dropped, shielded, and the cancellation is
raised again. A cancellation that lands while the COMMIT is in flight keeps the bytes: the commit
may have been applied, and the record would then name bytes that are gone. Every block is an
event the test releases by cancelling, and every wait is bounded."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunSummary
from solus_api.models import GraphEntity
from sqlalchemy.ext.asyncio import AsyncSession
from test_run_save_steps import _tss_manifest, _tss_objects
from test_run_subject import _attrs, _project_of, _rs_summary, _saved

_TX2_WAIT_S = 30.0  # every wait in this file is bounded


async def _tx2_cancelled_at(
    db: AsyncSession, app: FastAPI, record: GraphEntity, info: RunSummary, user: uuid.UUID,
    reached: asyncio.Event, *, final: bool,
) -> None:  # fmt: skip
    """The save started, held where the test's double set `reached`, then cancelled."""
    task = asyncio.create_task(
        run_store.save(
            db, app.state.artifact_store, record, info, _tss_manifest(info), user, final=final
        )
    )
    await asyncio.wait_for(reached.wait(), _TX2_WAIT_S)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _TX2_WAIT_S)
    await db.rollback()


def _tx2_hold(reached: asyncio.Event) -> Any:
    async def held(*_: Any, **__: Any) -> None:
        reached.set()
        await asyncio.Event().wait()  # released only by the test's cancellation

    return held


@pytest.mark.parametrize("final", [True, False])
async def test_a_cancel_after_the_manifest_is_stored_drops_its_bytes(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch, final: bool,
) -> None:  # fmt: skip
    """Held at the subject's flags read (both saves) after the bytes are stored."""
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    old_checkpoint = record.attrs["checkpoint_id"]
    before, reached = _tss_objects(app), asyncio.Event()
    monkeypatch.setattr(run_store, "_subject_flags", _tx2_hold(reached))

    await _tx2_cancelled_at(db, app, record, info, alice, reached, final=final)

    assert _tss_objects(app) == before
    assert (await _attrs(db, info.id))["checkpoint_id"] == old_checkpoint


async def test_a_cancel_at_the_final_save_s_project_lock_drops_the_bytes(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """A contended project lock: the case the failed mark's bound exists for."""
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    before, reached = _tss_objects(app), asyncio.Event()
    monkeypatch.setattr(run_store, "lock_project", _tx2_hold(reached))
    info.status = "completed"

    await _tx2_cancelled_at(db, app, record, info, alice, reached, final=True)

    assert _tss_objects(app) == before


async def test_a_cancel_while_the_new_row_is_flushed_drops_the_bytes(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The bytes are stored and their row is not flushed yet."""
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    before, reached = _tss_objects(app), asyncio.Event()
    store, stored = app.state.artifact_store, asyncio.Event()
    put, flush = store.put, db.flush

    async def put_seen(key: str, data: bytes) -> None:
        await put(key, data)
        stored.set()

    async def flush_held(*args: Any, **kwargs: Any) -> None:
        if stored.is_set():
            await _tx2_hold(reached)()
        await flush(*args, **kwargs)

    monkeypatch.setattr(store, "put", put_seen)
    monkeypatch.setattr(db, "flush", flush_held)

    await _tx2_cancelled_at(db, app, record, info, alice, reached, final=False)

    assert stored.is_set() and _tss_objects(app) == before


async def test_a_cancel_during_the_flush_before_the_commit_drops_the_bytes(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Round 4, finding 2/8: the save flushes the retired checkpoint explicitly before its
    COMMIT; a cancel there certainly did not apply, so no row names the bytes."""
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    old_checkpoint, before = record.attrs["checkpoint_id"], _tss_objects(app)
    reached, retired = asyncio.Event(), asyncio.Event()
    retire, flush = run_store._retire_checkpoint, db.flush

    async def retire_seen(*args: Any) -> None:
        await retire(*args)
        retired.set()

    async def flush_held(*args: Any, **kwargs: Any) -> None:
        if retired.is_set():
            await _tx2_hold(reached)()
        await flush(*args, **kwargs)

    monkeypatch.setattr(run_store, "_retire_checkpoint", retire_seen)
    monkeypatch.setattr(db, "flush", flush_held)
    info.status = "completed"

    await _tx3_cancelled_at(db, app, record, info, alice, reached)

    assert _tss_objects(app) == before
    assert (await _attrs(db, info.id))["checkpoint_id"] == old_checkpoint


async def _tx3_cancelled_at(
    db: AsyncSession, app: FastAPI, record: GraphEntity, info: RunSummary, user: uuid.UUID,
    reached: asyncio.Event,
) -> None:  # fmt: skip
    """As `_tx2_cancelled_at` (final), but a save that never reaches the hold fails at once."""
    task = asyncio.create_task(
        run_store.save(
            db, app.state.artifact_store, record, info, _tss_manifest(info), user, final=True
        )
    )
    held = asyncio.create_task(reached.wait())
    await asyncio.wait({task, held}, timeout=_TX2_WAIT_S, return_when=asyncio.FIRST_COMPLETED)
    held.cancel()
    assert reached.is_set(), "the save never stopped at the flush before its commit"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, _TX2_WAIT_S)
    await db.rollback()


async def test_a_cancel_while_the_commit_is_in_flight_keeps_the_bytes_it_may_name(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The server applied the COMMIT, the cancellation landed before its reply was read: the
    record names the new manifest, so its bytes stay and it still loads."""
    project, alice = await _project_of(client, alice_headers)
    info = _rs_summary(status="running")
    record = await _saved(db, app, project, alice, info, final=False)
    commit = db.commit

    async def applied_then_cancelled() -> None:
        await commit()
        raise asyncio.CancelledError

    monkeypatch.setattr(db, "commit", applied_then_cancelled)
    info.status = "completed"
    with pytest.raises(asyncio.CancelledError):
        await run_store.save(
            db, app.state.artifact_store, record, info, _tss_manifest(info), alice, final=True
        )
    monkeypatch.setattr(db, "commit", commit)

    entity = await db.get(GraphEntity, info.id, populate_existing=True)
    assert entity is not None and entity.attrs["checkpoint_id"] in _tss_objects(app)
    loaded = await run_store.load(db, app.state.artifact_store, entity, alice, 3600)
    assert loaded.started_at == _tss_manifest(info).started_at
