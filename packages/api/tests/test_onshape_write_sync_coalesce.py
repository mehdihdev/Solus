"""SOLUSDEV-330: approved SOL writes go through the ADR-038 §2 quiet period.

Every approval used to queue an immediate manual sync with its own job id, so five
approvals over a minute paid for five full syncs of the document. Now each approval
records a change hint and joins the source's one deferred `onshape-quiet` job, so a
burst of approvals becomes ONE sync after the quiet window, exactly like webhooks.
The dirty generation is durable, so a lost job is still recovered by the cron.

Time is a scripted clock patched into every module that reads `utcnow`.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import BackgroundTasks
from solus_api.agent.onshape_turn_sync import OnshapeTurnSync
from solus_api.agent.tools.shapes import ToolCall, ToolResult
from solus_api.connectors import worker
from solus_api.models import Source
from solus_api.services import onshape_webhooks as hooks
from solus_api.services import onshape_write_sync as service
from sqlalchemy.ext.asyncio import AsyncEngine
from test_onshape_write_sync import Scope
from test_onshape_write_sync import scope as scope_fixture

QUIET = 90
START = datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC)
WRITE = "onshape.update_feature"


@pytest.fixture
async def scope(engine: AsyncEngine) -> Scope:
    return await scope_fixture.__wrapped__(engine)  # type: ignore[attr-defined,no-any-return]


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def at(self, seconds: float) -> None:
        self.now = START + timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    for module in (hooks, worker, service):
        monkeypatch.setattr(module, "utcnow", fake)
    return fake


class ArqPool:
    """Enough of ArqRedis: a pending or running `_job_id` refuses a duplicate."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.accepted: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.ids: set[str] = set()

    async def enqueue_job(self, *args: Any, **kwargs: Any) -> object | None:
        self.calls.append((args, kwargs))
        job_id = kwargs.get("_job_id")
        if job_id is not None:
            if job_id in self.ids:
                return None
            self.ids.add(job_id)
        self.accepted.append((args, kwargs))
        return object()


def _app(maker: Any, pool: Any = None, **settings: Any) -> SimpleNamespace:
    values = {"onshape_quiet_period_seconds": QUIET, "redis_url": None, **settings}
    return SimpleNamespace(
        state=SimpleNamespace(
            arq_pool=pool,
            sessionmaker=maker,
            settings=SimpleNamespace(**values),
            connector_registry=object(),
            secret_store=object(),
        )
    )


def _scheduler(app: SimpleNamespace) -> service.QuietSyncScheduler:
    return service.QuietSyncScheduler(app, app.state.settings)


async def _approve(scope: Scope, enqueue: Any) -> dict[str, Any] | None:
    maker, source, _ = scope
    return await service.schedule_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        tool_name=WRITE,
        args={"document_id": "doc1"},
        store=None,
        enqueue=enqueue,
    )


async def _state(scope: Scope) -> dict[str, Any]:
    maker, source, _ = scope
    async with maker() as db:
        return hooks.state_for(await db.get_one(Source, source.id))


def _ctx(maker: Any, **extra: Any) -> dict[str, Any]:
    return {"sessionmaker": maker, "registry": object(), "secret_store": object(), **extra}


# ------------------------------------------------------------------ coalescing


async def test_a_burst_of_five_approvals_is_one_sync_after_the_quiet_period(
    scope: Scope, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from arq import Retry

    maker, source, _ = scope
    pool = ArqPool()
    enqueue = _scheduler(_app(maker, pool))
    for index in range(5):
        clock.at(index * 15)
        assert await _approve(scope, enqueue) == {"status": "scheduled", "after_seconds": QUIET}

    assert len(pool.accepted) == 1, "the stable quiet id absorbs every later approval"
    args, kwargs = pool.accepted[0]
    assert args == ("sync_source", str(source.id))
    assert kwargs["_job_id"] == worker.quiet_job_id(source.id)
    assert kwargs["_defer_by"] == QUIET
    assert kwargs["quiet"] is True and kwargs["webhook"] is True
    assert kwargs["label"] == service.WRITE_SYNC_LABEL
    assert "job_id" not in kwargs, "no Job row: this is not a human's Sync now"
    state = await _state(scope)
    assert state["generation"] == 5
    assert state["last_hint_at"] == (START + timedelta(seconds=60)).isoformat()

    execute = AsyncMock(return_value=None)
    monkeypatch.setattr(worker, "execute_source_sync", execute)
    clock.at(QUIET)  # the job's first run: the last approval was only 30 s ago
    with pytest.raises(Retry):
        await worker.sync_source(_ctx(maker), *args[1:], **_job_kwargs(kwargs))
    execute.assert_not_awaited()
    clock.at(60 + QUIET)
    await worker.sync_source(_ctx(maker), *args[1:], **_job_kwargs(kwargs))
    execute.assert_awaited_once()
    assert execute.await_args is not None
    assert execute.await_args.kwargs["label"] == service.WRITE_SYNC_LABEL


def _job_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in kwargs.items() if not k.startswith("_")}


async def test_an_approval_while_a_sync_runs_schedules_another(scope: Scope, clock: Clock) -> None:
    maker, source, _ = scope
    pool = ArqPool()
    enqueue = _scheduler(_app(maker, pool))
    assert await _approve(scope, enqueue) is not None
    captured = (await _state(scope))["generation"]  # the job starts and captures gen 1

    clock.at(QUIET + 5)
    result = await _approve(scope, enqueue)  # arq refuses: the same id is still running
    assert result == {"status": "scheduled", "after_seconds": QUIET}
    assert len(pool.calls) == 2 and len(pool.accepted) == 1

    async with maker() as db:  # the running sync acknowledges only what it captured
        row = await db.get_one(Source, source.id, with_for_update=True)
        hooks.save_state(row, hooks.acknowledge_state(hooks.state_for(row), captured))
        await db.commit()
    pool.ids.clear()  # the finished job's key is gone
    assert hooks.recovery_due(await _state(scope)), "the later approval is still dirty"

    clock.at(QUIET + 60)
    assert await worker.recover_onshape_hints({"sessionmaker": maker, "redis": pool}) == 1
    assert len(pool.accepted) == 2
    assert pool.accepted[1][1]["_job_id"] == worker.quiet_job_id(source.id)
    assert pool.accepted[1][1]["quiet"] is True


async def test_an_approval_after_the_sync_finished_schedules_a_new_quiet_job(
    scope: Scope, clock: Clock
) -> None:
    maker, _, _ = scope
    pool = ArqPool()
    enqueue = _scheduler(_app(maker, pool))
    await _approve(scope, enqueue)
    pool.ids.clear()
    clock.at(300)
    await _approve(scope, enqueue)
    assert len(pool.accepted) == 2
    assert all(kwargs["_defer_by"] == QUIET for _, kwargs in pool.accepted)


# -------------------------------------------------------------------- recovery


@pytest.mark.parametrize("loss", ["enqueue_raises", "job_vanishes"])
async def test_a_lost_job_is_recovered_by_the_cron(scope: Scope, clock: Clock, loss: str) -> None:
    maker, source, _ = scope
    pool = ArqPool()
    if loss == "enqueue_raises":
        broken = AsyncMock(side_effect=ConnectionError("redis down"))
        result = await _approve(scope, _scheduler(_app(maker, SimpleNamespace(enqueue_job=broken))))
        assert result is not None and result["status"] == "failed"
    else:
        await _approve(scope, _scheduler(_app(maker, pool)))
        pool.ids.clear()  # Redis lost the deferred job before it ran
        pool.accepted.clear()

    assert hooks.recovery_due(await _state(scope)), "the dirty generation is durable"
    clock.at(60)
    assert await worker.recover_onshape_hints({"sessionmaker": maker, "redis": pool}) == 1
    assert len(pool.accepted) == 1
    assert pool.accepted[0][1]["_job_id"] == worker.quiet_job_id(source.id)


async def test_an_approval_inside_a_turn_hold_still_reports_scheduled_and_release_enqueues(
    scope: Scope, clock: Clock
) -> None:
    maker, source, _ = scope
    pool = ArqPool()
    enqueue = _scheduler(_app(maker, pool))
    owner = uuid.uuid4()
    await service.hold_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        tool_name=WRITE,
        args={"document_id": "doc1"},
        store=None,
        turn_id=owner,
        turn_deadline=START + timedelta(seconds=300),
    )
    assert await _approve(scope, enqueue) == {"status": "scheduled", "after_seconds": QUIET}
    assert not pool.calls, "the turn's release schedules; holds inhibit reconciliation"

    released = await service.release_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        source_id=source.id,
        turn_id=owner,
        enqueue=enqueue,
    )
    assert released == {"status": "scheduled", "after_seconds": QUIET}
    assert len(pool.accepted) == 1 and pool.accepted[0][1]["quiet"] is True


async def test_turn_releases_coalesce_into_the_same_quiet_job(scope: Scope, clock: Clock) -> None:
    maker, source, _ = scope
    pool = ArqPool()
    enqueue = _scheduler(_app(maker, pool))
    for second in (0, 20, 40):
        clock.at(second)
        owner = uuid.uuid4()
        await service.hold_onshape_write_sync(
            maker,
            project_id=source.project_id,
            team_id=source.team_id,
            tool_name=WRITE,
            args={"document_id": "doc1"},
            store=None,
            turn_id=owner,
            turn_deadline=clock.now + timedelta(seconds=300),
        )
        await service.release_onshape_write_sync(
            maker,
            project_id=source.project_id,
            team_id=source.team_id,
            source_id=source.id,
            turn_id=owner,
            enqueue=enqueue,
        )
    assert len(pool.accepted) == 1


# ------------------------------------------------------------------- Sync now


async def test_sync_now_stays_immediate_while_a_write_sync_is_pending(
    scope: Scope, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from solus_api.routers.sources import _dispatch_sync

    maker, source, _ = scope
    pool = ArqPool()
    app = _app(maker, pool, sync_inline=False, redis_url="redis://unused")
    await _approve(scope, _scheduler(app))
    job_id, user_id = uuid.uuid4(), uuid.uuid4()

    await _dispatch_sync(
        app,  # type: ignore[arg-type]
        app.state.settings,
        BackgroundTasks(),
        source.id,
        job_id,
        acting_user_id=user_id,
    )
    args, kwargs = pool.accepted[-1]
    assert args == ("sync_source", str(source.id), str(job_id), str(user_id))
    assert "_defer_by" not in kwargs and "_job_id" not in kwargs

    execute = AsyncMock(return_value=None)
    monkeypatch.setattr(worker, "execute_source_sync", execute)
    monkeypatch.setattr(worker, "_queue_expired", AsyncMock(return_value=False))
    await worker.sync_source(_ctx(maker), *args[1:])  # no Retry: never quiet-delayed
    execute.assert_awaited_once()


# ------------------------------------------------------------- inline (no Redis)


async def test_without_redis_a_burst_keeps_one_inline_quiet_task(
    scope: Scope, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    maker, source, _ = scope
    gate = asyncio.Event()

    async def blocked(_: float) -> None:
        await gate.wait()

    monkeypatch.setattr(worker, "_quiet_sleep", blocked)
    execute = AsyncMock(return_value=None)
    monkeypatch.setattr(worker, "execute_source_sync", execute)
    enqueue = _scheduler(_app(maker))
    for second in (0, 10, 20):
        clock.at(second)
        await _approve(scope, enqueue)
    task = worker._INLINE_QUIET[source.id]
    clock.at(20 + QUIET)
    gate.set()
    await task
    execute.assert_awaited_once()
    assert execute.await_args is not None
    assert execute.await_args.kwargs["label"] == service.WRITE_SYNC_LABEL
    assert execute.await_args.kwargs["source_id"] == source.id


# ------------------------------------------------------------------ result shape


async def test_scheduled_shape_reports_the_remaining_quiet_time(scope: Scope, clock: Clock) -> None:
    maker, _, _ = scope
    enqueue = _scheduler(_app(maker, ArqPool(), onshape_quiet_period_seconds=30))
    result = await _approve(scope, enqueue)
    assert result == {"status": "scheduled", "after_seconds": 30}
    assert "job_id" not in result


async def test_the_decision_summary_says_scheduled() -> None:
    from solus_api.routers.sol_confirmations import _decision_summary

    applied = ToolResult(
        call_id="c",
        ok=True,
        value={"applied": True, "graph_sync": {"status": "scheduled", "after_seconds": 90}},
    )
    assert _decision_summary("approve", applied) == (
        "approved by you and applied ok; graph sync scheduled in about 90 s"
    )


def test_the_in_turn_result_says_the_sync_follows_the_turn_after_the_quiet_period() -> None:
    coordinator = OnshapeTurnSync(
        None,
        project_id=uuid.uuid4(),
        team_id=uuid.uuid4(),
        store=None,
        enqueue=_scheduler(_app(None, onshape_quiet_period_seconds=45)),
    )
    call = ToolCall(call_id="c1", tool=WRITE, args={"document_id": "doc1"})
    coordinator._calls[call.call_id] = uuid.uuid4()
    result = coordinator.outcome(call, ToolResult(call_id="c1", ok=True, value={"ok": 1}))
    assert isinstance(result.value, dict)
    assert result.value["graph_sync"] == {
        "status": "deferred",
        "after_seconds": 45,
        "message": "Graph sync is scheduled for about 45 s after this turn finishes.",
    }
