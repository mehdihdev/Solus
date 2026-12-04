"""Every finished sync leaves one activity row (solus.md §9): `sync.completed` on success,
`sync.failed` on failure, so the project feed can show what a sync did or why it stopped."""

from __future__ import annotations

import uuid

import pytest
from solus_api.connectors.contracts import (
    AccountInfo,
    AuthKind,
    Connector,
    ConnectorError,
    Credentials,
    Domain,
    EntityOut,
    SyncContext,
    SyncResult,
)
from solus_api.connectors.runtime import run_sync
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.models import (
    Activity,
    Project,
    Source,
    SourceStatus,
    SourceType,
    SyncTrigger,
    Team,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker


class _FakeConnector(Connector):
    provider = "activityfake"
    auth_kind = AuthKind.PAT

    def __init__(self, error: Exception | None = None) -> None:
        self._error = error

    async def validate_credentials(self, creds: Credentials) -> AccountInfo:
        return AccountInfo(external_id="1", login="x")

    async def sync(self, ctx: SyncContext) -> SyncResult:
        if self._error is not None:
            raise self._error
        return SyncResult(
            entities=[
                EntityOut(source_key="p1", type="part", domain=Domain.MECHANICAL, name="Part")
            ]
        )

    async def detect_changes(self, ctx: SyncContext) -> bool:
        return True


@pytest.fixture
def maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def _seed(maker: async_sessionmaker[AsyncSession]) -> tuple[Source, InMemorySecretStore]:
    async with maker() as db:
        team = Team(name="T")
        db.add(team)
        await db.flush()
        project = Project(team_id=team.id, name="P")
        db.add(project)
        await db.flush()
        source = Source(
            project_id=project.id,
            team_id=team.id,
            type=SourceType.ONSHAPE,
            name="doc",
            status=SourceStatus.CONNECTED,
            config={},
            secret_ref=f"source/{uuid.uuid4()}/onshape",
        )
        db.add(source)
        await db.commit()
        await db.refresh(source)
    store = InMemorySecretStore()
    await store.put(source.secret_ref or "", "token")
    return source, store


async def _activity(maker: async_sessionmaker[AsyncSession], source: Source) -> list[Activity]:
    async with maker() as db:
        rows = await db.scalars(select(Activity).where(Activity.project_id == source.project_id))
        return [r for r in rows if r.type.startswith("sync.")]


async def test_a_successful_sync_records_sync_completed_with_its_counts(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    source, store = await _seed(maker)

    sync_id = await run_sync(
        source_id=source.id, sessionmaker=maker, connector=_FakeConnector(), secret_store=store
    )

    [row] = await _activity(maker, source)
    assert row.type == "sync.completed"
    assert row.domain == "mechanical"
    assert row.actor_id is None
    assert row.payload["source_id"] == str(source.id)
    assert row.payload["sync_id"] == str(sync_id)
    assert row.payload["entities_created"] == 1


async def test_a_failed_sync_records_sync_failed_with_the_sanitized_error(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    source, store = await _seed(maker)
    connector = _FakeConnector(ConnectorError("rate_limited", "Onshape asked us to wait"))

    sync_id = await run_sync(
        source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store
    )

    [row] = await _activity(maker, source)
    assert row.type == "sync.failed"
    assert row.domain == "mechanical"
    assert row.team_id == source.team_id
    assert row.project_id == source.project_id
    assert row.actor_id is None
    assert row.payload == {
        "source_id": str(source.id),
        "sync_id": str(sync_id),
        "code": "rate_limited",
        "message": "Onshape asked us to wait",
    }


async def test_an_unexpected_failure_records_only_the_generic_message(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    source, store = await _seed(maker)
    connector = _FakeConnector(RuntimeError("secret internals /home/x/token"))

    await run_sync(source_id=source.id, sessionmaker=maker, connector=connector, secret_store=store)

    [row] = await _activity(maker, source)
    assert row.type == "sync.failed"
    assert "secret internals" not in str(row.payload)


async def test_a_repeated_failure_is_recorded_once_until_the_outcome_changes(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    """A source stuck failing (a rate limit retried by probes) must not flood the feed or
    every teammate's socket: only a CHANGE of outcome writes a new row."""
    source, store = await _seed(maker)
    wait = _FakeConnector(ConnectorError("rate_limited", "Onshape asked us to wait"))
    for _ in range(3):
        await run_sync(
            source_id=source.id,
            sessionmaker=maker,
            connector=wait,
            secret_store=store,
            trigger=SyncTrigger.SCHEDULED,
            force=True,
        )
    assert [r.payload["code"] for r in await _activity(maker, source)] == ["rate_limited"]

    revoked = _FakeConnector(ConnectorError("invalid_credentials", "Reconnect Onshape"))
    await run_sync(source_id=source.id, sessionmaker=maker, connector=revoked, secret_store=store)
    await run_sync(
        source_id=source.id, sessionmaker=maker, connector=_FakeConnector(), secret_store=store
    )
    await run_sync(source_id=source.id, sessionmaker=maker, connector=wait, secret_store=store)

    rows = sorted(await _activity(maker, source), key=lambda r: r.created_at)
    assert [(r.type, r.payload.get("code")) for r in rows] == [
        ("sync.failed", "rate_limited"),
        ("sync.failed", "invalid_credentials"),
        ("sync.completed", None),
        ("sync.failed", "rate_limited"),
    ]
