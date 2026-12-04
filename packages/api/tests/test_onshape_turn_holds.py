"""Durable CAD turn holds defer reconciliation without losing dirty generations."""

import json
import uuid
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from solus_api.connectors.contracts import ConnectorError
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.connectors.worker import quiet_job_id
from solus_api.models import Source, SourceSyncUnit, utcnow
from solus_api.services import onshape_webhooks as state
from solus_api.services import onshape_write_sync as service
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine
from test_onshape_write_sync import Scope
from test_onshape_write_sync import scope as scope_fixture


@pytest.fixture
async def scope(engine: AsyncEngine) -> Scope:
    return await scope_fixture.__wrapped__(engine)  # type: ignore[attr-defined,no-any-return]


def test_independent_holds_keep_generation_and_expire(monkeypatch: pytest.MonkeyPatch) -> None:
    now = utcnow()
    monkeypatch.setattr(state, "utcnow", lambda: now)
    first, second = uuid.uuid4(), uuid.uuid4()
    value = state.hint_state({})
    value = state.add_write_hold(value, first, now + timedelta(seconds=300))
    value = state.add_write_hold(value, second, now + timedelta(seconds=300))
    assert not state.recovery_due(value)
    released = state.release_write_hold(value, first)
    assert set(state.active_write_holds(released)) == {str(second)}
    assert released["generation"] == 1
    now += timedelta(seconds=331)
    assert state.recovery_due(released)


def test_hold_deadline_is_fixed_and_capacity_never_evicts() -> None:
    now = utcnow()
    owner = uuid.uuid4()
    value = state.add_write_hold({}, owner, now + timedelta(seconds=200))
    expiry = state.active_write_holds(value)[str(owner)]
    value = state.add_write_hold(value, owner, now + timedelta(seconds=300))
    assert state.active_write_holds(value)[str(owner)] == expiry
    for _ in range(31):
        value = state.add_write_hold(value, uuid.uuid4(), now + timedelta(seconds=300))
    with pytest.raises(ConnectorError):
        state.add_write_hold(value, uuid.uuid4(), now + timedelta(seconds=300))
    assert len(state.active_write_holds(value)) == 32


async def test_two_turns_only_final_release_enqueues_and_preserves_dirty(scope: Scope) -> None:
    maker, source, _ = scope
    owners = [uuid.uuid4(), uuid.uuid4()]
    for owner in owners:
        assert (
            await service.hold_onshape_write_sync(
                maker,
                project_id=source.project_id,
                team_id=source.team_id,
                tool_name="onshape.update_feature",
                args={"document_id": "doc1"},
                store=InMemoryCacheStore(),
                turn_id=owner,
                turn_deadline=utcnow() + timedelta(seconds=300),
            )
            == source.id
        )
    enqueue = AsyncMock(return_value=None)
    for i, owner in enumerate(owners):
        result = await service.release_onshape_write_sync(
            maker,
            project_id=source.project_id,
            team_id=source.team_id,
            source_id=source.id,
            turn_id=owner,
            enqueue=enqueue,
        )
        assert result["status"] == ("deferred" if i == 0 else "scheduled")
    enqueue.assert_awaited_once()
    async with maker() as db:
        current = state.state_for(await db.get_one(Source, source.id))
        assert current["generation"] == 2
        assert state.dirty(current)
        assert not state.active_write_holds(current)


async def test_held_worker_defers_before_connector_or_provider_even_without_cache(
    scope: Scope,
) -> None:
    from solus_api.connectors.worker import execute_source_sync

    maker, source, _ = scope
    async with maker() as db:
        row = await db.get_one(Source, source.id)
        state.save_state(
            row,
            {
                "generation": 1,
                "write_turn_holds": {
                    str(uuid.uuid4()): (utcnow() + timedelta(seconds=300)).isoformat(),
                },
            },
        )
        await db.commit()
    registry = AsyncMock()
    with pytest.raises(ConnectorError, match="deferred"):
        await execute_source_sync(
            sessionmaker=maker,
            registry=registry,
            secret_store=InMemorySecretStore(),
            source_id=source.id,
            defer_on_busy=True,
            store=None,
        )
    registry.create_scoped.assert_not_called()


@pytest.mark.parametrize("change", ["project", "team", "document", "revoked", "error"])
async def test_hold_refuses_invalid_scope_without_dirty_state(scope: Scope, change: str) -> None:
    from solus_api.models import AccountConnection, ConnectionStatus, SourceStatus

    maker, source, connection = scope
    project, team, document = source.project_id, source.team_id, "doc1"
    if change == "project":
        project = uuid.uuid4()
    elif change == "team":
        team = uuid.uuid4()
    elif change == "document":
        document = "foreign"
    else:
        async with maker() as db:
            if change == "revoked":
                grant = await db.get_one(AccountConnection, connection.id)
                grant.status = ConnectionStatus.REVOKED
            else:
                row = await db.get_one(Source, source.id)
                row.status = SourceStatus.ERROR
                row.last_error = {"code": "quota_exhausted"}
            await db.commit()
    with pytest.raises(ConnectorError):
        await service.hold_onshape_write_sync(
            maker,
            project_id=project,
            team_id=team,
            tool_name="onshape.update_feature",
            args={"document_id": document},
            store=None,
            turn_id=uuid.uuid4(),
            turn_deadline=utcnow() + timedelta(seconds=300),
        )
    async with maker() as db:
        assert not state.dirty(state.state_for(await db.get_one(Source, source.id)))


async def test_revision_changed_source_can_hold_but_enqueue_failure_retains_recovery(
    scope: Scope,
) -> None:
    from solus_api.models import SourceStatus

    maker, source, _ = scope
    owner = uuid.uuid4()
    async with maker() as db:
        row = await db.get_one(Source, source.id)
        row.status = SourceStatus.ERROR
        row.last_error = {"code": "revision_changed"}
        await db.commit()
    await service.hold_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        tool_name="onshape.update_feature",
        args={"document_id": "doc1"},
        store=None,
        turn_id=owner,
        turn_deadline=utcnow() + timedelta(seconds=300),
    )
    result = await service.release_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        source_id=source.id,
        turn_id=owner,
        enqueue=AsyncMock(side_effect=RuntimeError("private")),
    )
    assert result == {"status": "failed"}
    async with maker() as db:
        current = state.state_for(await db.get_one(Source, source.id))
        assert state.recovery_due(current)
        assert not state.active_write_holds(current)


async def test_foreign_release_cannot_remove_owner(scope: Scope) -> None:
    maker, source, _ = scope
    owner = uuid.uuid4()
    await service.hold_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        tool_name="onshape.update_feature",
        args={"document_id": "doc1"},
        store=None,
        turn_id=owner,
        turn_deadline=utcnow() + timedelta(seconds=300),
    )
    enqueue = AsyncMock()
    result = await service.release_onshape_write_sync(
        maker,
        project_id=uuid.uuid4(),
        team_id=source.team_id,
        source_id=source.id,
        turn_id=owner,
        enqueue=enqueue,
    )
    assert result == {"status": "unavailable"}
    await service.release_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        source_id=source.id,
        turn_id=uuid.uuid4(),
        enqueue=enqueue,
    )
    enqueue.assert_not_awaited()
    async with maker() as db:
        assert str(owner) in state.active_write_holds(
            state.state_for(await db.get_one(Source, source.id))
        )


async def test_cache_invalidation_failure_prevents_hold_admission(scope: Scope) -> None:
    maker, source, _ = scope
    store = InMemoryCacheStore()
    store.delete = AsyncMock(side_effect=RuntimeError("private"))  # type: ignore[method-assign]
    with pytest.raises(ConnectorError, match="not started"):
        await service.hold_onshape_write_sync(
            maker,
            project_id=source.project_id,
            team_id=source.team_id,
            tool_name="onshape.update_feature",
            args={"document_id": "doc1"},
            store=store,
            turn_id=uuid.uuid4(),
            turn_deadline=utcnow() + timedelta(seconds=300),
        )
    async with maker() as db:
        assert not state.dirty(state.state_for(await db.get_one(Source, source.id)))


async def test_queued_worker_rechecks_hold_after_acquiring_source_flight(
    scope: Scope, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from solus_api.connectors import worker
    from solus_api.models import Job, JobKind, JobStatus

    maker, source, _ = scope
    async with maker() as db:
        job = Job(
            project_id=source.project_id,
            team_id=source.team_id,
            kind=JobKind.SYNC,
            status=JobStatus.QUEUED,
        )
        db.add(job)
        await db.commit()

    async def acquire(*args: Any, **kwargs: Any) -> str:
        async with maker() as db:
            row = await db.get_one(Source, source.id)
            state.save_state(
                row,
                state.add_write_hold(
                    state.hint_state({}), uuid.uuid4(), utcnow() + timedelta(seconds=300)
                ),
            )
            await db.commit()
        return "owner"

    async def run_in_flight(*args: Any, run: Any, **kwargs: Any) -> Any:
        return await run()

    monkeypatch.setattr(worker, "single_flight", acquire)
    monkeypatch.setattr(worker, "run_in_flight", run_in_flight)
    release = AsyncMock()
    monkeypatch.setattr(worker, "release_flight", release)
    monkeypatch.setattr(worker, "_ensure_onshape_subscription", AsyncMock())
    run = AsyncMock()
    monkeypatch.setattr(worker, "_run", run)
    with pytest.raises(ConnectorError, match="deferred"):
        await worker.execute_source_sync(
            sessionmaker=maker,
            registry=MagicMock(),
            secret_store=InMemorySecretStore(),
            source_id=source.id,
            job_id=job.id,
            defer_on_busy=True,
            store=InMemoryCacheStore(),
        )
    run.assert_not_awaited()
    release.assert_awaited_once()
    async with maker() as db:
        assert (await db.get_one(Job, job.id)).status == JobStatus.QUEUED


async def test_recovery_does_not_enqueue_held_generation(scope: Scope) -> None:
    from solus_api.connectors.worker import recover_onshape_hints

    maker, source, _ = scope
    async with maker() as db:
        row = await db.get_one(Source, source.id)
        state.save_state(
            row,
            state.add_write_hold(
                state.hint_state({}), uuid.uuid4(), utcnow() + timedelta(seconds=300)
            ),
        )
        await db.commit()
    redis = AsyncMock()
    assert await recover_onshape_hints({"sessionmaker": maker, "redis": redis}) == 0
    redis.enqueue_job.assert_not_awaited()


async def test_no_cache_worker_rechecks_hold_after_subscription_setup(
    scope: Scope, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from solus_api.connectors import worker

    maker, source, _ = scope

    async def subscribe(*args: Any) -> None:
        async with maker() as db:
            row = await db.get_one(Source, source.id)
            state.save_state(
                row,
                state.add_write_hold(
                    state.hint_state({}), uuid.uuid4(), utcnow() + timedelta(seconds=300)
                ),
            )
            await db.commit()

    monkeypatch.setattr(worker, "_ensure_onshape_subscription", subscribe)
    run = AsyncMock()
    monkeypatch.setattr(worker, "_run", run)
    with pytest.raises(ConnectorError, match="deferred"):
        await worker.execute_source_sync(
            sessionmaker=maker,
            registry=MagicMock(),
            secret_store=InMemorySecretStore(),
            source_id=source.id,
            defer_on_busy=True,
            store=None,
        )
    run.assert_not_awaited()


async def test_concurrent_hold_updates_do_not_lose_an_owner_or_generation(scope: Scope) -> None:
    import asyncio

    maker, source, _ = scope
    owners = [uuid.uuid4(), uuid.uuid4()]
    deadline = utcnow() + timedelta(seconds=300)
    results = await asyncio.gather(
        *[
            service.hold_onshape_write_sync(
                maker,
                project_id=source.project_id,
                team_id=source.team_id,
                tool_name="onshape.update_feature",
                args={"document_id": "doc1"},
                store=None,
                turn_id=owner,
                turn_deadline=deadline,
            )
            for owner in owners
        ]
    )
    assert results == [source.id, source.id]
    async with maker() as db:
        current = state.state_for(await db.get_one(Source, source.id))
        assert current["generation"] == 2
        assert set(state.active_write_holds(current)) == {str(owner) for owner in owners}


@pytest.mark.parametrize("seconds", [-31, 301])
def test_hold_rejects_expired_or_unbounded_deadline(seconds: int) -> None:
    with pytest.raises(ConnectorError):
        state.add_write_hold({}, uuid.uuid4(), utcnow() + timedelta(seconds=seconds))


async def test_a_rate_limited_source_can_hold_a_write(scope: Scope) -> None:
    """SOLUSDEV-330 live run: a source left in ERROR/rate_limited kept every SOL tool
    but this bookkeeping refused it, so each Build write failed with 'Build
    bookkeeping failed' and nothing ran. A rate limit leaves the grant intact."""
    from solus_api.models import SourceStatus

    maker, source, _ = scope
    async with maker() as db:
        row = await db.get_one(Source, source.id)
        row.status = SourceStatus.ERROR
        row.last_error = {"code": "rate_limited"}
        await db.commit()
    held = await service.hold_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        tool_name="onshape.update_feature",
        args={"document_id": "doc1"},
        store=None,
        turn_id=uuid.uuid4(),
        turn_deadline=utcnow() + timedelta(seconds=300),
    )
    assert held == source.id


def test_the_write_hold_and_the_tools_agree_on_a_usable_source() -> None:
    """The same rule lives in two modules; a third copy drifting is how the
    rate-limit bug above happened, so they are held equal."""
    from solus_api.agent.tools import onshape_tools

    def sql(clause: object) -> str:
        return str(clause.compile(compile_kwargs={"literal_binds": True}))  # type: ignore[attr-defined]

    assert sql(service._usable_source()) == sql(onshape_tools._usable_source())


# ----------------------------------- A23 (a) and (b): the reconcile after an approved CAD write


async def _tth_hold(maker: Any, source: Source, owner: uuid.UUID) -> uuid.UUID | None:
    return await service.hold_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        tool_name="onshape.update_feature",
        args={"document_id": "doc1"},
        store=None,
        turn_id=owner,
        turn_deadline=utcnow() + timedelta(seconds=300),
    )


async def _tth_release(
    maker: Any, source: Source, owner: uuid.UUID, enqueue: AsyncMock
) -> dict[str, str]:
    return await service.release_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        source_id=source.id,
        turn_id=owner,
        enqueue=enqueue,
    )


async def _tth_state(maker: Any, source: Source) -> dict[str, Any]:
    async with maker() as db:
        return state.state_for(await db.get(Source, source.id))


async def _tth_marks(maker: Any, source: Source) -> set[str]:
    async with maker() as db:
        found = await db.scalars(
            select(SourceSyncUnit.unit_key).where(
                SourceSyncUnit.source_id == source.id, SourceSyncUnit.changed_at.is_not(None)
            )
        )
        return set(found)


def _tth_recovery_job(source: Source) -> tuple[tuple[Any, ...], dict[str, Any]]:
    """The whole-source reconcile the recovery queues: no `unit_key`."""
    return (
        ("sync_source", str(source.id)),
        {"_job_id": quiet_job_id(source.id), "webhook": True, "quiet": True, "label": "recovery"},
    )


async def test_a_webhook_inside_a_write_hold_leaves_the_reconcile_to_the_release(
    scope: Any,
) -> None:
    """A23 (a): the default (`tell_me`) notice marks the document but never acknowledges the
    held generation, so the turn's release still queues the whole-source reconcile."""
    from solus_api.routers.webhooks import _accept_onshape_hint

    maker, source, _ = scope
    owner = uuid.uuid4()
    await _tth_hold(maker, source, owner)
    body = {"documentId": "doc1", "messageId": "m1", "event": "onshape.model.lifecycle.changed"}
    async with maker() as db:
        row = await db.get(Source, source.id, with_for_update=True)
        hint = await _accept_onshape_hint(db, row, json.dumps(body).encode())
    held = await _tth_state(maker, source)
    enqueue = AsyncMock(return_value=uuid.uuid4())

    result = await _tth_release(maker, source, owner, enqueue)

    assert hint.schedule is False
    assert state.dirty(held)
    assert await _tth_marks(maker, source) == {"doc1"}  # the notice still marked the document
    # Quiet-period scheduling (SOLUSDEV-330, ADR-038 §2): the release joins the source's one
    # deferred job, so the honest result is `scheduled`, not a job id.
    assert result["status"] == "scheduled"
    enqueue.assert_awaited_once()


async def test_a_reconcile_whose_enqueue_failed_is_queued_whole_by_the_recovery(
    scope: Any,
) -> None:
    """A23 (b): the recovery enqueues the owed whole-source reconcile directly: no notice, no
    mark, and the generation is left for that sync to acknowledge."""
    from solus_api.connectors.worker import recover_onshape_hints

    maker, source, _ = scope
    owner = uuid.uuid4()
    await _tth_hold(maker, source, owner)
    failed = await _tth_release(maker, source, owner, AsyncMock(side_effect=RuntimeError("down")))
    redis = AsyncMock()

    recovered = await recover_onshape_hints({"sessionmaker": maker, "redis": redis})

    assert failed == {"status": "failed"}
    assert recovered == 1
    assert redis.enqueue_job.await_args_list == [_tth_recovery_job(source)]
    assert await _tth_marks(maker, source) == set()
    assert state.dirty(await _tth_state(maker, source))


async def test_an_approved_write_inside_a_webhooks_lease_is_reconciled_by_the_recovery(
    scope: Any,
) -> None:
    """A23 (b): a default delivery left the 30 s lease and acknowledged its own generation; the
    write still owes a whole-source reconcile, which the recovery queues."""
    from solus_api.connectors.worker import recover_onshape_hints

    maker, source, _ = scope
    async with maker() as db:
        row = await db.get(Source, source.id)
        leased, _ = state.claim_schedule(state.hint_state({}, event_id="m1"))
        state.save_state(row, {**leased, "acknowledged": 1})
        await db.commit()
    enqueue = AsyncMock(return_value=uuid.uuid4())
    scheduled = await service.schedule_onshape_write_sync(
        maker,
        project_id=source.project_id,
        team_id=source.team_id,
        tool_name="onshape.update_feature",
        args={"document_id": "doc1"},
        store=None,
        enqueue=enqueue,
    )
    redis = AsyncMock()

    await recover_onshape_hints({"sessionmaker": maker, "redis": redis})

    # The write joins the source's one quiet job (deduplicated by its job id) rather than being
    # dropped while the lease is held; the owed reconcile is still the recovery's to queue.
    assert scheduled["status"] == "scheduled"
    enqueue.assert_awaited_once()
    assert redis.enqueue_job.await_args_list == [_tth_recovery_job(source)]
    assert await _tth_marks(maker, source) == set()


def test_only_a_sync_that_acknowledges_the_written_generation_clears_the_owed_reconcile() -> None:
    owed = state.owe_reconcile(state.hint_state({}))
    later = state.hint_state(owed, event_id="m2")  # a person's edit after the write

    assert state.reconcile_owed(owed) and state.reconcile_owed(later)
    assert state.reconcile_owed(state.acknowledge_state(later, 0))
    cleared = state.acknowledge_state(later, 1)  # the sync captured the write's generation
    assert not state.reconcile_owed(cleared) and "reconcile_owed" not in cleared
    assert not state.reconcile_owed({"reconcile_owed": "junk", "generation": 2})
