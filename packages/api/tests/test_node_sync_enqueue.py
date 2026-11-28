"""SOLUSDEV-330 P8-31: the node sync link SOL's `workspace.sync_node` reaches the Sync service
through (`services/node_sync/node_sync_enqueue.py`, built by `deps.py` as `create_scene_enqueue`).

It is bound to one member's request. It makes the route's checks (the member role, a revision
view, a source that is not syncable, who may spend a metered source's calls, an exhausted
allowance), and enqueues through the one enqueue
(`routers/sources.enqueue_sync`) with the node's unit, so the job is the member's and runs with the
manual trigger. A refusal comes back as a typed result: it is never raised. No connector call is
made: the respx router answers 500 to anything and counts.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from fastapi import BackgroundTasks
from solus_api.connectors import worker
from solus_api.core.config import Settings
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope
from solus_api.models import Job, Role, Source, SourceStatus, SyncTrigger, User
from solus_api.routers import sources
from solus_api.services.node_sync import node_sync_service
from solus_api.services.node_sync.node_sync_enqueue import (
    NodeSyncLink,
    NodeSyncRefused,
    create_node_sync,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_node_sync_service import _tnss_build, _tnss_ctx, _tnss_registry, _TnssWorld

_TNSE_OTHERS = "This source uses another person's account. Ask them to sync it."


def _tnse_settings() -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None, supabase_jwt_secret="x" * 40, redis_url=None, sync_inline=True
    )


def _tnse_link(
    world: _TnssWorld, user: User, role: Role = Role.MEMBER
) -> tuple[NodeSyncLink, BackgroundTasks]:
    state = SimpleNamespace(
        connector_registry=_tnss_registry(), redis=None, sessionmaker=None, secret_store=None
    )
    request: Any = SimpleNamespace(app=SimpleNamespace(state=state))
    tasks = BackgroundTasks()
    return create_node_sync(request, tasks, _tnse_settings(), _tnss_ctx(world, user, role)), tasks


@pytest.fixture
async def _tnse_world(engine: AsyncEngine) -> AsyncIterator[_TnssWorld]:
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        yield await _tnss_build(db)


@pytest.fixture
def _tnse_no_calls() -> Iterator[respx.Router]:
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=httpx.Response(500))
        yield router
    assert len(router.calls) == 0, f"the link made {len(router.calls)} call(s)"


@pytest.fixture
def _tnse_refusals(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    from solus_api.services import events

    real = events.emit_event

    def record(session: Any, *, event_type: str, payload: Any = None, **rest: Any) -> None:
        if event_type == "connector_budget.refused":
            seen.append(dict(payload or {}))
        real(session, event_type=event_type, payload=payload, **rest)

    monkeypatch.setattr(node_sync_service, "emit_event", record)
    return seen


@pytest.fixture
def _tnse_runs(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """The sync job itself, never run here: its arguments are what the enqueue handed it."""
    run = AsyncMock(return_value=None)
    monkeypatch.setattr(sources, "execute_source_sync", run)
    return run


def _tnse_handed(run: AsyncMock) -> dict[str, Any]:
    run.assert_awaited_once()
    assert run.await_args is not None
    return dict(run.await_args.kwargs)


async def _tnse_jobs(db: AsyncSession, world: _TnssWorld) -> list[uuid.UUID | None]:
    rows = await db.scalars(select(Job.created_by).where(Job.project_id == world.project.id))
    return list(rows)


async def test_the_link_enqueues_the_nodes_unit_once_as_its_member_with_the_manual_trigger(
    db: AsyncSession,
    _tnse_world: _TnssWorld,
    _tnse_no_calls: respx.Router,
    _tnse_runs: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _tnse_world
    enqueued: list[dict[str, Any]] = []
    real = sources.enqueue_sync

    async def spy(*args: Any, **kwargs: Any) -> uuid.UUID:
        enqueued.append(kwargs)
        return await real(*args, **kwargs)

    monkeypatch.setattr(sources, "enqueue_sync", spy)
    link, tasks = _tnse_link(world, world.owner)
    with bind_scope(GraphReadScope(world.project.id, viewer_id=world.owner.id)):
        job_id = await link.enqueue(db, world.nodes["dA:e1:p1"])
    assert isinstance(job_id, uuid.UUID)
    assert [call.get("unit_key") for call in enqueued] == ["dA"]
    assert all(call.get("after_write", False) is False for call in enqueued)
    assert await _tnse_jobs(db, world) == [world.owner.id]
    await tasks()  # the inline setting is replaced: the job is handed on, not run in the call
    _tnse_runs.assert_awaited_once()
    handed = _tnse_handed(_tnse_runs)
    assert (handed["job_id"], handed["acting_user_id"]) == (job_id, world.owner.id)
    assert (handed["source_id"], handed["unit_key"]) == (world.cad.id, "dA")
    default = inspect.signature(worker.execute_source_sync).parameters["trigger"].default
    assert handed.get("trigger", default) is SyncTrigger.MANUAL


async def test_a_free_sources_node_enqueues_the_whole_source(
    db: AsyncSession, _tnse_world: _TnssWorld, _tnse_no_calls: respx.Router, _tnse_runs: AsyncMock
) -> None:
    world = _tnse_world
    link, tasks = _tnse_link(world, world.mate)
    with bind_scope(GraphReadScope(world.project.id, viewer_id=world.mate.id)):
        job_id = await link.enqueue(db, world.nodes["src/main.py"])
    assert isinstance(job_id, uuid.UUID)
    await tasks()
    handed = _tnse_handed(_tnse_runs)
    assert handed["source_id"] == world.git.id and handed.get("unit_key") is None


async def test_every_refusal_comes_back_typed_and_nothing_is_recorded(
    db: AsyncSession,
    _tnse_world: _TnssWorld,
    _tnse_no_calls: respx.Router,
    _tnse_runs: AsyncMock,
    _tnse_refusals: list[dict[str, Any]],
) -> None:
    world = _tnse_world
    node = world.nodes["dA:e1:p1"]
    mate, _ = _tnse_link(world, world.mate)
    viewer, _ = _tnse_link(world, world.owner, Role.VIEWER)
    owner, _ = _tnse_link(world, world.owner)
    with bind_scope(GraphReadScope(world.project.id, viewer_id=world.mate.id)):
        refused = await mate.enqueue(db, node)
        assert refused == NodeSyncRefused(403, "not_connection_owner", _TNSE_OTHERS)
        assert await mate.check(db, node) == refused
    assert _tnse_refusals == [{"source_id": str(world.cad.id), "reason": "not_owner"}] * 2
    with bind_scope(GraphReadScope(world.project.id, viewer_id=world.owner.id)):
        role = await viewer.enqueue(db, node)
        assert isinstance(role, NodeSyncRefused) and (role.status, role.code) == (403, "forbidden")
        unknown = await owner.enqueue(db, uuid.uuid4())
        assert isinstance(unknown, NodeSyncRefused) and unknown.code == "not_found"
        cad = await db.get(Source, world.cad.id)
        assert cad is not None
        cad.status = SourceStatus.SYNCING
        await db.commit()
        running = await owner.enqueue(db, node)
        assert isinstance(running, NodeSyncRefused)
        assert (running.status, running.code) == (409, "sync_in_progress")
    assert await _tnse_jobs(db, world) == []
    _tnse_runs.assert_not_awaited()


async def test_an_exhausted_allowance_and_a_raised_enqueue_come_back_typed(
    db: AsyncSession,
    _tnse_world: _TnssWorld,
    _tnse_no_calls: respx.Router,
    _tnse_refusals: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _tnse_world
    link, _ = _tnse_link(world, world.owner)
    exhausted = SimpleNamespace(status="exhausted", used=2500, allowance=2500)
    monkeypatch.setattr(node_sync_service, "quota_position", AsyncMock(return_value=exhausted))
    with bind_scope(GraphReadScope(world.project.id, viewer_id=world.owner.id)):
        spent = await link.enqueue(db, world.nodes["dA:e1:p1"])
        assert isinstance(spent, NodeSyncRefused)
        assert (spent.status, spent.code) == (409, "quota_exhausted")
        failing = AsyncMock(side_effect=APIError(409, "unit_not_tracked", "Not tracked"))
        monkeypatch.setattr(sources, "enqueue_sync", failing)
        late = await link.enqueue(db, world.nodes["src/main.py"])
    assert late == NodeSyncRefused(409, "unit_not_tracked", "Not tracked")
    assert _tnse_refusals == [{"source_id": str(world.cad.id), "reason": "quota_exhausted"}]
    assert await _tnse_jobs(db, world) == []


async def test_the_check_alone_answers_none_for_the_owner_and_records_nothing(
    db: AsyncSession, _tnse_world: _TnssWorld, _tnse_no_calls: respx.Router
) -> None:
    world = _tnse_world
    owner, _ = _tnse_link(world, world.owner)
    with bind_scope(GraphReadScope(world.project.id, viewer_id=world.owner.id)):
        assert await owner.check(db, world.nodes["dA:e1:p1"]) is None
        missing = await owner.check(db, uuid.uuid4())
    assert isinstance(missing, NodeSyncRefused) and (missing.status, missing.code) == (
        404,
        "not_found",
    )
    jobs = await db.scalar(select(func.count()).select_from(Job))
    assert jobs == 0
