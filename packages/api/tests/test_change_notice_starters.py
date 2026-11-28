"""SOLUSDEV-330 P8-28: the six starters go through the choke point (spec 1.21).

A webhook, a sweep hit, the sweep's recorded hint, its recovery, a GitHub push and a companion's
change frame each ask `on_change_notice` and enqueue only what it answers: under `tell_me` a
notice marks and nothing syncs (no job, no `Sync` row, no connector call); under `automatic` the
starter syncs in its own way (the quiet period and single flight kept). The zero-count
`graph.changed` frame goes out after the starter's own commit.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import respx
from fastapi import FastAPI
from fixtures.team_installation_seed import seed_installation, seed_installation_source, seed_team
from httpx import AsyncClient, Response
from pydantic import SecretStr
from solus_api.bridge.registry import BridgeSession
from solus_api.connectors import worker
from solus_api.connectors.contracts import AuthKind, SyncContext, SyncResult
from solus_api.connectors.registry import ConnectorRegistry
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.connectors.webhook_token import WEBHOOK_TOKEN_KEY, mint_webhook_token
from solus_api.core.config import Settings
from solus_api.core.db import build_sessionmaker
from solus_api.graph.live_publisher import drain_pending_publishes
from solus_api.models import (
    AccountConnection,
    ConnectionStatus,
    JobStatus,
    Project,
    Source,
    SourceStatus,
    SourceSyncUnit,
    SourceType,
    Sync,
    SyncTrigger,
    Team,
    User,
)
from solus_api.routers import bridge as bridge_router
from solus_api.routers import webhooks as webhooks_router
from solus_api.services import github_app_events
from solus_api.services.node_sync import change_notices
from solus_api.services.onshape_webhooks import (
    hint_state,
    owe_reconcile,
    reconcile_owed,
    save_state,
    state_for,
)
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

_TCNS_SECRET = "whsec-p8-28-starters"  # placeholder, not a real secret
_TCNS_EVENT = "onshape.model.lifecycle.changed"

_TcnsCall = tuple[uuid.UUID, tuple[str, ...] | None, str, bool]


class _TcnsFrames:
    """A hub double: every frame published after a commit."""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def publish_to(self, target: Any, frame: dict[str, Any]) -> None:
        self.frames.append(frame)

    def marks(self, source_id: uuid.UUID) -> list[dict[str, Any]]:
        """The zero-count `graph.changed` frames of one source (the mark frame)."""
        return [
            f
            for f in self.frames
            if f["type"] == "graph.changed"
            and f["source_id"] == str(source_id)
            and f["sync_id"] is None
            and set(f["counts"].values()) == {0}
        ]


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"github_app_webhook_secret": SecretStr(_TCNS_SECRET)})


@pytest.fixture
def _tcns_frames() -> _TcnsFrames:
    return _TcnsFrames()


@pytest.fixture
def _tcns_maker(engine: AsyncEngine, _tcns_frames: _TcnsFrames) -> async_sessionmaker[AsyncSession]:
    """Sessions carrying the hub double, as every app and worker session carries the hub."""
    return build_sessionmaker(engine, hub=_tcns_frames)  # type: ignore[arg-type]


@pytest.fixture
def _tcns_app_frames(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> _TcnsFrames:
    """The app's own hub, recording what it publishes."""
    frames = _TcnsFrames()
    monkeypatch.setattr(app.state.graph_hub, "publish_to", frames.publish_to)
    return frames


@pytest.fixture
def _tcns_spy(monkeypatch: pytest.MonkeyPatch) -> list[_TcnsCall]:
    """Every call of the choke point, wherever a starter reaches it from."""
    calls: list[_TcnsCall] = []
    real = change_notices.on_change_notice

    async def spy(
        session: AsyncSession, source: Source, unit_keys: Any, via: Any, **kwargs: Any
    ) -> Any:
        keys = None if unit_keys is None else tuple(unit_keys)
        calls.append((source.id, keys, via, kwargs.get("verified", True)))
        return await real(session, source, unit_keys, via, **kwargs)

    monkeypatch.setattr(change_notices, "on_change_notice", spy)
    for module in (webhooks_router, github_app_events, bridge_router):
        monkeypatch.setattr(module, "on_change_notice", spy, raising=False)
    return calls


@pytest.fixture
def _tcns_pool(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    pool = AsyncMock()
    monkeypatch.setattr(app.state, "arq_pool", pool, raising=False)
    return pool


async def _tcns_world(db: AsyncSession) -> tuple[Project, User]:
    team = Team(name="T")
    db.add(team)
    await db.flush()
    project = Project(team_id=team.id, name="P")
    owner = User(supabase_user_id=f"sb-{uuid.uuid4()}", email=f"{uuid.uuid4()}@x.test")
    db.add_all([project, owner])
    await db.flush()
    return project, owner


def _tcns_row(source: Source, unit_key: str, policy: str | None, by: User | None) -> SourceSyncUnit:
    return SourceSyncUnit(
        project_id=source.project_id, team_id=source.team_id, source_id=source.id,
        unit_key=unit_key, policy=policy, updated_by=None if by is None else by.id,
    )  # fmt: skip


async def _tcns_cad(
    maker: async_sessionmaker[AsyncSession],
    *,
    policy: str | None = None,
    unit: str = "dA",
    state: dict[str, Any] | None = None,
) -> tuple[Source, str]:
    """A metered CAD source tracking dA and dB, bound to its owner's account connection, with a
    registered webhook; `policy` is set on `unit` by the owner."""
    token, digest = mint_webhook_token()
    async with maker() as db:
        project, owner = await _tcns_world(db)
        connection = AccountConnection(
            user_id=owner.id, provider=SourceType.ONSHAPE, status=ConnectionStatus.CONNECTED,
            account_external_id=None,
        )  # fmt: skip
        db.add(connection)
        await db.flush()
        connection.secret_ref = f"connection/{connection.id}/onshape"
        source = Source(
            project_id=project.id, team_id=project.team_id, type=SourceType.ONSHAPE, name="cad",
            status=SourceStatus.CONNECTED, secret_ref=connection.secret_ref,
            connection_id=connection.id,
            config={"documents": ["dA", "dB"], WEBHOOK_TOKEN_KEY: digest},
        )  # fmt: skip
        if state is not None:
            save_state(source, state)
        db.add(source)
        await db.flush()
        if policy is not None:
            db.add(_tcns_row(source, unit, policy, owner))
        await db.commit()
        return source, token


async def _tcns_marks(
    maker: async_sessionmaker[AsyncSession], source_id: uuid.UUID
) -> dict[str, SourceSyncUnit]:
    async with maker() as db:
        rows = await db.scalars(
            select(SourceSyncUnit).where(
                SourceSyncUnit.source_id == source_id, SourceSyncUnit.changed_at.is_not(None)
            )
        )
        return {row.unit_key: row for row in rows}


async def _tcns_policy(
    maker: async_sessionmaker[AsyncSession], source: Source, unit: str, policy: str
) -> None:
    """`policy` on `unit`, set by the owner of the source's account connection."""
    async with maker() as db:
        connection = await db.get(AccountConnection, source.connection_id)
        assert connection is not None
        db.add(
            SourceSyncUnit(
                project_id=source.project_id,
                team_id=source.team_id,
                source_id=source.id,
                unit_key=unit,
                policy=policy,
                updated_by=connection.user_id,
            )  # fmt: skip
        )
        await db.commit()


async def _tcns_state(maker: async_sessionmaker[AsyncSession], source_id: uuid.UUID) -> Any:
    async with maker() as db:
        stored = await db.get(Source, source_id)
        assert stored is not None
        return state_for(stored)


async def _tcns_syncs(maker: async_sessionmaker[AsyncSession]) -> int:
    async with maker() as db:
        return int(await db.scalar(select(func.count()).select_from(Sync)) or 0)


async def _tcns_post(client: AsyncClient, source: Source, token: str, **body: Any) -> int:
    response = await client.post(f"/api/v1/webhooks/onshape/{source.id}/{token}", json=body)
    await drain_pending_publishes()
    return response.status_code


# ------------------------------------------------------------------------------ the webhook


async def test_a_webhook_under_tell_me_marks_the_unit_and_nothing_syncs(
    client: AsyncClient,
    _tcns_maker: async_sessionmaker[AsyncSession],
    _tcns_spy: list[_TcnsCall],
    _tcns_pool: AsyncMock,
    _tcns_app_frames: _TcnsFrames,
) -> None:
    source, token = await _tcns_cad(_tcns_maker)
    redis = AsyncMock()
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=Response(500))
        status = await _tcns_post(
            client, source, token, documentId="dA", messageId="m1", event=_TCNS_EVENT
        )
        async with _tcns_maker() as db:
            stored = await db.get(Source, source.id)
            assert stored is not None
            disposition = worker._onshape_disposition("onshape", dict(stored.config))
        recovered = await worker.recover_onshape_hints(
            {"sessionmaker": _tcns_maker, "redis": redis}
        )

    assert status == 204
    marks = await _tcns_marks(_tcns_maker, source.id)
    assert set(marks) == {"dA"}
    assert (marks["dA"].changed_via, marks["dA"].changed_verified) == ("webhook", True)
    _tcns_pool.enqueue_job.assert_not_awaited()
    assert await _tcns_syncs(_tcns_maker) == 0
    assert router.calls.call_count == 0
    assert _tcns_spy == [(source.id, ("dA",), "webhook", True)]
    assert len(_tcns_app_frames.marks(source.id)) == 1  # published after the route's commit
    # The notice acknowledged the generation: the sweep and the recovery stop re-syncing it.
    assert disposition != "dirty"
    assert recovered == 0
    redis.enqueue_job.assert_not_awaited()


async def test_a_webhook_under_automatic_queues_one_quiet_sync_of_its_unit(
    app: FastAPI,
    client: AsyncClient,
    _tcns_maker: async_sessionmaker[AsyncSession],
    _tcns_spy: list[_TcnsCall],
    _tcns_pool: AsyncMock,
) -> None:
    source, token = await _tcns_cad(_tcns_maker, policy="automatic")
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=Response(500))
        first = await _tcns_post(
            client, source, token, documentId="dA", messageId="m1", event=_TCNS_EVENT
        )
        second = await _tcns_post(
            client, source, token, documentId="dA", messageId="m2", event=_TCNS_EVENT
        )

    assert (first, second) == (204, 204)
    _tcns_pool.enqueue_job.assert_awaited_once_with(  # the second is absorbed: single flight
        "sync_source",
        str(source.id),
        webhook=True,
        quiet=True,
        _job_id=worker.quiet_job_id(source.id),
        _defer_by=app.state.settings.onshape_quiet_period_seconds,
        unit_key="dA",
    )
    # The second delivery is a later edit inside the lease: it is noticed too, and not queued.
    assert _tcns_spy == [(source.id, ("dA",), "webhook", True)] * 2
    assert set(await _tcns_marks(_tcns_maker, source.id)) == {"dA"}
    assert router.calls.call_count == 0


@pytest.mark.parametrize("policy", [None, "automatic"])
async def test_a_second_documents_delivery_inside_the_lease_is_marked_and_not_queued(
    client: AsyncClient,
    _tcns_maker: async_sessionmaker[AsyncSession],
    _tcns_spy: list[_TcnsCall],
    _tcns_pool: AsyncMock,
    policy: str | None,
) -> None:
    source, token = await _tcns_cad(_tcns_maker, policy=policy)  # the rows, if any: dA and dB
    if policy is not None:
        await _tcns_policy(_tcns_maker, source, "dB", policy)
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=Response(500))
        for document, message in (("dA", "m1"), ("dB", "m2")):
            status = await _tcns_post(
                client, source, token, documentId=document, messageId=message, event=_TCNS_EVENT
            )
            assert status == 204

    assert set(await _tcns_marks(_tcns_maker, source.id)) == {"dA", "dB"}
    assert [call[1] for call in _tcns_spy] == [("dA",), ("dB",)]
    # At most the lease holder's one job: a delivery inside the lease never queues its own.
    assert _tcns_pool.enqueue_job.await_count == (policy == "automatic")
    assert await _tcns_syncs(_tcns_maker) == 0
    assert router.calls.call_count == 0
    # A19: under `automatic` neither notice acknowledged the generation (dB waits for a sync,
    # which the recovery queues); under the default both did.
    state = await _tcns_state(_tcns_maker, source.id)
    assert (state.get("acknowledged", 0) == state["generation"]) is (policy is None)


# ------------------------------------------------------------------------------ the sweep


async def test_the_sweeps_recorded_hint_under_tell_me_marks_and_queues_nothing(
    _tcns_maker: async_sessionmaker[AsyncSession],
    _tcns_spy: list[_TcnsCall],
    _tcns_frames: _TcnsFrames,
) -> None:
    """The `dirty` disposition hands the source to the sweep hit, which asks the choke point."""
    source, _ = await _tcns_cad(_tcns_maker, state=hint_state({}))
    redis = AsyncMock()
    ctx = {"sessionmaker": _tcns_maker, "redis": redis}

    async def enqueue(source_id: uuid.UUID) -> None:
        await worker._enqueue_sweep_hit(ctx, source_id)

    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=Response(500))
        await worker.run_change_detection(
            sessionmaker=_tcns_maker,
            registry=ConnectorRegistry(),
            secret_store=AsyncMock(),
            enqueue=enqueue,
        )
    await drain_pending_publishes()

    redis.enqueue_job.assert_not_awaited()
    assert router.calls.call_count == 0
    assert _tcns_spy == [(source.id, None, "sweep", True)]
    assert set(await _tcns_marks(_tcns_maker, source.id)) == {""}
    assert len(_tcns_frames.marks(source.id)) == 1
    async with _tcns_maker() as db:
        stored = await db.get(Source, source.id)
        assert stored is not None
        assert state_for(stored)["acknowledged"] == state_for(stored)["generation"]


async def test_the_sweep_hit_under_automatic_queues_the_quiet_sync_as_today(
    _tcns_maker: async_sessionmaker[AsyncSession], _tcns_spy: list[_TcnsCall]
) -> None:
    source, _ = await _tcns_cad(_tcns_maker, policy="automatic", unit="")
    redis = AsyncMock()

    await worker._enqueue_sweep_hit({"sessionmaker": _tcns_maker, "redis": redis}, source.id)

    redis.enqueue_job.assert_awaited_once_with(
        "sync_source",
        str(source.id),
        _job_id=worker.quiet_job_id(source.id),
        _defer_by=worker._quiet_period({}),
        quiet=True,
    )
    assert _tcns_spy == [(source.id, None, "sweep", True)]


async def test_a_sweep_hit_on_a_free_source_with_no_row_syncs_as_today(
    _tcns_maker: async_sessionmaker[AsyncSession], _tcns_spy: list[_TcnsCall]
) -> None:
    async with _tcns_maker() as db:
        project, _ = await _tcns_world(db)
        source = Source(
            project_id=project.id, team_id=project.team_id, type=SourceType.GITHUB, name="git",
            status=SourceStatus.CONNECTED, config={"repo": "acme/robot"},
        )  # fmt: skip
        db.add(source)
        await db.commit()
    redis = AsyncMock()

    await worker._enqueue_sweep_hit({"sessionmaker": _tcns_maker, "redis": redis}, source.id)

    redis.enqueue_job.assert_awaited_once_with("sync_source", str(source.id))
    assert _tcns_spy == [(source.id, None, "sweep", True)]


@pytest.mark.parametrize(("policy", "queued"), [(None, False), ("automatic", True)])
async def test_recovery_asks_the_choke_point_before_it_queues(
    policy: str | None,
    queued: bool,
    _tcns_maker: async_sessionmaker[AsyncSession],
    _tcns_spy: list[_TcnsCall],
) -> None:
    source, _ = await _tcns_cad(_tcns_maker, policy=policy, unit="", state=hint_state({}))
    redis = AsyncMock()

    await worker.recover_onshape_hints({"sessionmaker": _tcns_maker, "redis": redis})

    assert _tcns_spy == [(source.id, None, "sweep", True)]
    assert set(await _tcns_marks(_tcns_maker, source.id)) == {""}
    if not queued:
        redis.enqueue_job.assert_not_awaited()
        return
    redis.enqueue_job.assert_awaited_once_with(
        "sync_source",
        str(source.id),
        _job_id=worker.quiet_job_id(source.id),
        webhook=True,
        quiet=True,
        label="recovery",
    )


async def _tcns_mark(maker: async_sessionmaker[AsyncSession], source: Source, *units: str) -> None:
    """Mark existing unit rows as a webhook notice did."""
    async with maker() as db:
        await db.execute(
            update(SourceSyncUnit)
            .where(SourceSyncUnit.source_id == source.id, SourceSyncUnit.unit_key.in_(units))
            .values(changed_at=func.now(), changed_via="webhook")
        )
        await db.commit()


async def test_the_sweeps_recorded_hint_leaves_a_waiting_automatic_unit_to_its_own_sync(
    _tcns_maker: async_sessionmaker[AsyncSession], _tcns_spy: list[_TcnsCall]
) -> None:
    """A23 (c): dA (`automatic`) is marked and its quiet sync is pending; dB (`tell_me`) has a
    row. The dirty disposition asks for dA only: no whole-source mark, dB unmarked, the
    generation left for dA's sync, and the recovery still finds the source."""
    source, _ = await _tcns_cad(_tcns_maker, policy="automatic", state=hint_state({}))
    await _tcns_policy(_tcns_maker, source, "dB", "tell_me")
    await _tcns_mark(_tcns_maker, source, "dA")
    redis = AsyncMock()
    ctx = {"sessionmaker": _tcns_maker, "redis": redis}

    async def enqueue(source_id: uuid.UUID) -> None:
        await worker._enqueue_sweep_hit(ctx, source_id)

    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=Response(500))
        await worker.run_change_detection(
            sessionmaker=_tcns_maker,
            registry=ConnectorRegistry(),
            secret_store=AsyncMock(),
            enqueue=enqueue,
        )
        left = await _tcns_state(_tcns_maker, source.id)
        recovered = await worker.recover_onshape_hints(ctx)
        assert router.calls.call_count == 0

    assert set(await _tcns_marks(_tcns_maker, source.id)) == {"dA"}
    assert _tcns_spy == [(source.id, ("dA",), "sweep", True)] * 2
    assert left.get("acknowledged", 0) < left["generation"]
    swept = {"_job_id": worker.quiet_job_id(source.id), "_defer_by": worker._quiet_period(ctx),
             "quiet": True, "unit_key": "dA"}  # fmt: skip
    assert redis.enqueue_job.await_args_list == [
        (("sync_source", str(source.id)), swept),
        _tcns_recovery_job(source, unit_key="dA"),
    ]
    assert recovered == 1


async def test_the_recovery_never_picks_a_unit_the_source_no_longer_tracks(
    _tcns_maker: async_sessionmaker[AsyncSession], _tcns_spy: list[_TcnsCall]
) -> None:
    """A23 (e): "dAgone" was `automatic` and marked, then left the source; it sorts before dB,
    the tracked `automatic` unit that waits. The recovery queues dB."""
    state = hint_state({})
    source, _ = await _tcns_cad(_tcns_maker, policy="automatic", unit="dB", state=state)
    await _tcns_policy(_tcns_maker, source, "dAgone", "automatic")
    await _tcns_mark(_tcns_maker, source, "dAgone", "dB")
    redis = AsyncMock()

    await worker.recover_onshape_hints({"sessionmaker": _tcns_maker, "redis": redis})

    assert _tcns_spy == [(source.id, ("dB",), "sweep", True)]
    assert redis.enqueue_job.await_args_list == [_tcns_recovery_job(source, unit_key="dB")]
    left = await _tcns_state(_tcns_maker, source.id)
    assert left.get("acknowledged", 0) < left["generation"]


# --------------------------------------------------------- who acknowledges a notice (A19)


class _TcnsDocs:
    """A CAD connector double for the worker's run: unit hooks, no network, no credential;
    its sync changes nothing."""

    provider = "onshape"
    auth_kind = AuthKind.NONE
    capabilities: frozenset[Any] = frozenset()

    def narrow_config(self, config: Mapping[str, Any], unit_key: str) -> dict[str, Any]:
        return {**config, "documents": [unit_key]}

    def unit_key_prefix(self, unit_key: str) -> str:
        return f"{unit_key}:"

    def merge_cursor(
        self, old: Mapping[str, Any], new: Mapping[str, Any], unit_key: str
    ) -> dict[str, Any]:
        return {**old, **new}

    async def detect_changes(self, ctx: SyncContext) -> bool:
        return True

    async def sync(self, ctx: SyncContext) -> SyncResult:
        return SyncResult()


async def _tcns_run(
    maker: async_sessionmaker[AsyncSession], source: Source, unit: str | None
) -> None:
    """The queued job's body: `worker._run`, which acknowledges after the sync."""
    sync_id = await worker._run(
        _TcnsDocs(), source.id, maker, InMemorySecretStore(), SyncTrigger.WEBHOOK,
        None, None, True, None, None, unit_key=unit,
    )  # fmt: skip
    async with maker() as db:
        sync = await db.get(Sync, sync_id)
        assert sync is not None and sync.status is JobStatus.SUCCEEDED


def _tcns_recovery_job(source: Source, **unit: str) -> tuple[Any, ...]:
    return (
        ("sync_source", str(source.id)),
        {"_job_id": worker.quiet_job_id(source.id), "webhook": True, "quiet": True,
         "label": "recovery", **unit},
    )  # fmt: skip


async def test_an_automatic_notice_whose_enqueue_fails_is_queued_again_by_the_recovery(
    client: AsyncClient,
    _tcns_maker: async_sessionmaker[AsyncSession],
    _tcns_pool: AsyncMock,
) -> None:
    source, token = await _tcns_cad(_tcns_maker, policy="automatic")
    _tcns_pool.enqueue_job.side_effect = ConnectionError("the queue is down")
    redis = AsyncMock()
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=Response(500))
        status = await _tcns_post(
            client, source, token, documentId="dA", messageId="m1", event=_TCNS_EVENT
        )
        left = await _tcns_state(_tcns_maker, source.id)
        recovered = await worker.recover_onshape_hints(
            {"sessionmaker": _tcns_maker, "redis": redis}
        )

    assert status == 204
    _tcns_pool.enqueue_job.assert_awaited_once()
    assert left["generation"] > left.get("acknowledged", 0)  # left for the worker's sync
    assert recovered == 1
    assert redis.enqueue_job.await_args == _tcns_recovery_job(source, unit_key="dA")
    assert router.calls.call_count == 0


async def test_a_mixed_notice_leaves_its_automatic_unit_to_the_next_recovery_tick_only(
    caplog: pytest.LogCaptureFixture,
    _tcns_maker: async_sessionmaker[AsyncSession],
    _tcns_spy: list[_TcnsCall],
    _tcns_frames: _TcnsFrames,
) -> None:
    """A mixed notice (dA `automatic`, "" `tell_me`): no acknowledge; the next tick queues dA."""
    caplog.set_level(logging.INFO, logger=change_notices.__name__)
    source, _ = await _tcns_cad(_tcns_maker, policy="automatic", state=hint_state({}))
    redis = AsyncMock()
    stamps = []
    for _ in range(3):
        await worker.recover_onshape_hints({"sessionmaker": _tcns_maker, "redis": redis})
        await drain_pending_publishes()
        marks = await _tcns_marks(_tcns_maker, source.id)
        stamps.append({key: row.changed_at for key, row in marks.items()})

    assert redis.enqueue_job.await_args_list == [_tcns_recovery_job(source, unit_key="dA")]
    assert _tcns_spy == [(source.id, None, "sweep", True), (source.id, ("dA",), "sweep", True)]
    assert set(stamps[0]) == {"", "dA"} and stamps[1] == stamps[2]
    assert stamps[1][""] == stamps[0][""] and stamps[1]["dA"] > stamps[0]["dA"]
    assert len(_tcns_frames.marks(source.id)) == 2
    assert sum(r.getMessage().startswith("change notice source=") for r in caplog.records) == 2
    state = await _tcns_state(_tcns_maker, source.id)
    assert state.get("acknowledged", 0) < state["generation"]


@pytest.mark.parametrize("second", ["automatic", "tell_me"])
async def test_a_second_document_inside_the_lease_waits_for_the_recovery_only_when_automatic(
    second: str,
    client: AsyncClient,
    _tcns_maker: async_sessionmaker[AsyncSession],
    _tcns_pool: AsyncMock,
) -> None:
    """A19 (b): dA's delivery holds the lease and queues dA; dB's lands inside it, is marked and
    not queued. dA's sync acknowledges only when no `automatic` mark is left."""
    source, token = await _tcns_cad(_tcns_maker, policy="automatic")
    await _tcns_policy(_tcns_maker, source, "dB", second)
    redis = AsyncMock()
    ctx = {"sessionmaker": _tcns_maker, "redis": redis}
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=Response(500))
        for document, message in (("dA", "m1"), ("dB", "m2")):
            status = await _tcns_post(
                client, source, token, documentId=document, messageId=message, event=_TCNS_EVENT
            )
            assert status == 204
        assert _tcns_pool.enqueue_job.await_args.kwargs["unit_key"] == "dA"
        await _tcns_run(_tcns_maker, source, "dA")
        first = await _tcns_state(_tcns_maker, source.id)
        assert set(await _tcns_marks(_tcns_maker, source.id)) == {"dB"}
        await worker.recover_onshape_hints(ctx)
        if second == "automatic":
            await _tcns_run(_tcns_maker, source, "dB")
        assert router.calls.call_count == 0

    last = await _tcns_state(_tcns_maker, source.id)
    assert _tcns_pool.enqueue_job.await_count == 1
    if second == "tell_me":
        assert first["acknowledged"] == first["generation"]
        redis.enqueue_job.assert_not_awaited()
        assert set(await _tcns_marks(_tcns_maker, source.id)) == {"dB"}  # dB keeps its badge
        return
    assert first.get("acknowledged", 0) < first["generation"]
    assert redis.enqueue_job.await_args == _tcns_recovery_job(source, unit_key="dB")
    assert last["acknowledged"] == last["generation"]
    assert await _tcns_marks(_tcns_maker, source.id) == {}


async def test_a_whole_source_sync_acknowledges_as_before(
    client: AsyncClient,
    _tcns_maker: async_sessionmaker[AsyncSession],
    _tcns_pool: AsyncMock,
) -> None:
    source, token = await _tcns_cad(_tcns_maker, policy="automatic")
    await _tcns_policy(_tcns_maker, source, "dB", "automatic")
    for document, message in (("dA", "m1"), ("dB", "m2")):
        await _tcns_post(client, source, token, documentId=document, messageId=message)

    await _tcns_run(_tcns_maker, source, None)

    state = await _tcns_state(_tcns_maker, source.id)
    assert state["acknowledged"] == state["generation"] == 2
    assert await _tcns_marks(_tcns_maker, source.id) == {}


async def test_a_unit_sync_of_another_document_leaves_a_writes_reconcile_owed(
    _tcns_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A23 (b): only the whole-source reconcile clears what an approved write owes."""
    source, _ = await _tcns_cad(_tcns_maker, state=owe_reconcile(hint_state({})))
    await _tcns_run(_tcns_maker, source, "dB")
    state = await _tcns_state(_tcns_maker, source.id)
    assert reconcile_owed(state) and state["generation"] > state.get("acknowledged", 0)


# ------------------------------------------------------------------------------ the push


async def _tcns_deliver(client: AsyncClient, payload: dict[str, Any]) -> int:
    body = json.dumps(payload).encode()
    signature = hmac.new(_TCNS_SECRET.encode(), body, hashlib.sha256).hexdigest()
    response = await client.post(
        "/api/v1/webhooks/github/app",
        content=body,
        headers={
            "X-Hub-Signature-256": f"sha256={signature}",
            "X-GitHub-Event": "push",
            "X-GitHub-Delivery": str(uuid.uuid4()),
            "Content-Type": "application/json",
        },
    )
    await drain_pending_publishes()
    return response.status_code


@pytest.mark.parametrize(("policy", "syncs"), [(None, True), ("tell_me", False)])
async def test_a_push_asks_the_choke_point_and_the_frame_follows_the_routers_commit(
    policy: str | None,
    syncs: bool,
    client: AsyncClient,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    _tcns_spy: list[_TcnsCall],
    _tcns_app_frames: _TcnsFrames,
) -> None:
    synced: list[uuid.UUID] = []

    async def fake_sync(**kwargs: Any) -> None:
        synced.append(kwargs["source_id"])

    monkeypatch.setattr(worker, "execute_source_sync", fake_sync)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        seeded = await seed_team(db)
        inst = await seed_installation(db, seeded)
        source = await seed_installation_source(db, seeded, repo="acme/robot")
        if policy is not None:
            db.add(_tcns_row(source, "", policy, None))
        await db.commit()

    status = await _tcns_deliver(
        client,
        {
            "ref": "refs/heads/main",
            "repository": {"full_name": "acme/robot"},
            "installation": {"id": inst.external_installation_id},
        },
    )

    assert status == 204
    assert synced == ([source.id] if syncs else [])
    assert _tcns_spy == [(source.id, None, "push", True)]
    assert set(await _tcns_marks(maker, source.id)) == {""}
    assert len(_tcns_app_frames.marks(source.id)) == 1


# ------------------------------------------------------------------------------ the companion


def _tcns_bridge(project: Project, user: User) -> BridgeSession:
    async def _send(_: str) -> None: ...

    async def _close(_: int) -> None: ...

    now = datetime.now(UTC)
    return BridgeSession(
        session_id=f"s-{user.id}", user_id=user.id, team_id=project.team_id,
        project_id=project.id, companion_instance_id="c1", companion_version="1",
        protocol_version=1, connected_at=now, token_exp=now, inventory=(), send=_send,
        close=_close, max_inflight=1, may_write=True,
    )  # fmt: skip


async def test_a_companion_frame_syncs_the_persons_own_local_source_unverified(
    monkeypatch: pytest.MonkeyPatch,
    _tcns_maker: async_sessionmaker[AsyncSession],
    _tcns_spy: list[_TcnsCall],
    _tcns_frames: _TcnsFrames,
) -> None:
    synced: list[uuid.UUID] = []

    async def fake_sync(**kwargs: Any) -> None:
        synced.append(kwargs["source_id"])

    monkeypatch.setattr(worker, "execute_source_sync", fake_sync)
    async with _tcns_maker() as db:
        project, user = await _tcns_world(db)
        source = Source(
            project_id=project.id, team_id=project.team_id, type=SourceType.LOCAL, name="local",
            status=SourceStatus.CONNECTED, config={"machine_id": "c1"}, created_by=user.id,
        )  # fmt: skip
        db.add(source)
        await db.commit()
    state = SimpleNamespace(sessionmaker=_tcns_maker, connector_registry=None, secret_store=None)

    await bridge_router._resync_local_sources(state, _tcns_bridge(project, user))
    await drain_pending_publishes()

    assert synced == [source.id]
    marks = await _tcns_marks(_tcns_maker, source.id)
    assert set(marks) == {""}
    assert (marks[""].changed_via, marks[""].changed_verified) == ("companion", False)
    assert _tcns_spy == [(source.id, None, "companion", False)]
    assert len(_tcns_frames.marks(source.id)) == 1
