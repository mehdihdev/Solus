"""SOLUSDEV-330 P8-28: what a webhook or a companion sends is untrusted (spec 1.21, CLAUDE.md §7).

A notice for another team's source, a bad token, an untracked document, an oversized or a
malformed body, a replay and a delivery past the limiter mark nothing and sync nothing. A payload
with no `documentId` marks the source's units and, under `tell_me`, syncs nothing. A companion
frame marks only its own person's local sources. Nothing a notice carries chooses a policy, a unit
outside the source, or spends calls under `tell_me`.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import respx
from fastapi import FastAPI
from httpx import AsyncClient, Response
from solus_api.bridge.registry import BridgeSession
from solus_api.connectors import worker
from solus_api.connectors.webhook_token import WEBHOOK_TOKEN_KEY, mint_webhook_token
from solus_api.graph.live_publisher import drain_pending_publishes
from solus_api.models import (
    Project,
    Source,
    SourceStatus,
    SourceSyncUnit,
    SourceType,
    Team,
    User,
)
from solus_api.routers import bridge as bridge_router
from solus_api.routers import webhooks as webhooks_router
from solus_api.services.node_sync import change_notices
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

_TCNU_EVENT = "onshape.model.lifecycle.changed"


@pytest.fixture
def _tcnu_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
def _tcnu_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[uuid.UUID, Any, str]]:
    calls: list[tuple[uuid.UUID, Any, str]] = []
    real = change_notices.on_change_notice

    async def spy(
        session: AsyncSession, source: Source, unit_keys: Any, via: Any, **kwargs: Any
    ) -> Any:
        calls.append((source.id, None if unit_keys is None else tuple(unit_keys), via))
        return await real(session, source, unit_keys, via, **kwargs)

    monkeypatch.setattr(change_notices, "on_change_notice", spy)
    for module in (webhooks_router, bridge_router):
        monkeypatch.setattr(module, "on_change_notice", spy, raising=False)
    return calls


@pytest.fixture
def _tcnu_pool(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    pool = AsyncMock()
    monkeypatch.setattr(app.state, "arq_pool", pool, raising=False)
    return pool


async def _tcnu_project(db: AsyncSession) -> Project:
    team = Team(name="T")
    db.add(team)
    await db.flush()
    project = Project(team_id=team.id, name="P")
    db.add(project)
    await db.flush()
    return project


async def _tcnu_cad(
    maker: async_sessionmaker[AsyncSession], *, rows: tuple[str, ...] = ()
) -> tuple[Source, str]:
    """A CAD source of its own team tracking dA and dB, with a registered webhook and no
    connection owner (so `automatic` could never hold for it)."""
    token, digest = mint_webhook_token()
    async with maker() as db:
        project = await _tcnu_project(db)
        source = Source(
            project_id=project.id, team_id=project.team_id, type=SourceType.ONSHAPE, name="cad",
            status=SourceStatus.CONNECTED,
            config={"documents": ["dA", "dB"], WEBHOOK_TOKEN_KEY: digest},
        )  # fmt: skip
        db.add(source)
        await db.flush()
        for key in rows:
            db.add(
                SourceSyncUnit(
                    project_id=project.id,
                    team_id=project.team_id,
                    source_id=source.id,
                    unit_key=key,
                )  # fmt: skip
            )
        await db.commit()
        return source, token


async def _tcnu_units(maker: async_sessionmaker[AsyncSession]) -> dict[tuple[uuid.UUID, str], Any]:
    """Every unit row of every team: `(changed_at is set, policy)`."""
    async with maker() as db:
        rows = await db.scalars(select(SourceSyncUnit))
        return {(r.source_id, r.unit_key): (r.changed_at is not None, r.policy) for r in rows}


async def _tcnu_post(client: AsyncClient, source_id: uuid.UUID, token: str, **kwargs: Any) -> int:
    response = await client.post(f"/api/v1/webhooks/onshape/{source_id}/{token}", **kwargs)
    await drain_pending_publishes()
    return response.status_code


def _tcnu_catch_all() -> respx.MockRouter:
    router = respx.mock(assert_all_called=False)
    router.route().mock(return_value=Response(500))
    return router


# ------------------------------------------------------------------------------ webhooks


async def test_a_bad_token_or_another_teams_source_marks_nothing_and_logs_no_input(
    client: AsyncClient,
    caplog: pytest.LogCaptureFixture,
    _tcnu_maker: async_sessionmaker[AsyncSession],
    _tcnu_spy: list[Any],
    _tcnu_pool: AsyncMock,
) -> None:
    mine, my_token = await _tcnu_cad(_tcnu_maker)
    theirs, _ = await _tcnu_cad(_tcnu_maker)
    forged, _ = mint_webhook_token()
    body = {"json": {"documentId": "dA", "messageId": "m1", "event": _TCNU_EVENT}}

    with caplog.at_level(logging.INFO), _tcnu_catch_all() as router:
        assert await _tcnu_post(client, mine.id, forged, **body) == 404
        assert await _tcnu_post(client, theirs.id, my_token, **body) == 404
    assert router.calls.call_count == 0

    assert await _tcnu_units(_tcnu_maker) == {}
    assert _tcnu_spy == []
    _tcnu_pool.enqueue_job.assert_not_awaited()
    # The server's own lines (the test client's request log is not the server's).
    server = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("solus"))
    assert forged not in server and my_token not in server
    assert f"webhook rejected provider='onshape' source={mine.id}" in server


async def test_an_untracked_document_never_reaches_the_choke_point(
    client: AsyncClient,
    _tcnu_maker: async_sessionmaker[AsyncSession],
    _tcnu_spy: list[Any],
    _tcnu_pool: AsyncMock,
) -> None:
    source, token = await _tcnu_cad(_tcnu_maker)

    status = await _tcnu_post(
        client, source.id, token, json={"documentId": "dZ", "messageId": "m1", "event": _TCNU_EVENT}
    )

    assert status == 204
    assert _tcnu_spy == []
    assert await _tcnu_units(_tcnu_maker) == {}
    _tcnu_pool.enqueue_job.assert_not_awaited()


@pytest.mark.parametrize(
    ("content", "expected"),
    [(b"x" * (64 * 1024 + 1), 413), (b"\x00\xffnot json", 400), (b"[1, 2]", 400)],
    ids=["oversized", "garbage", "not-an-object"],
)
async def test_an_oversized_or_malformed_body_marks_nothing(
    content: bytes,
    expected: int,
    client: AsyncClient,
    _tcnu_maker: async_sessionmaker[AsyncSession],
    _tcnu_spy: list[Any],
) -> None:
    source, token = await _tcnu_cad(_tcnu_maker)

    status = await _tcnu_post(
        client, source.id, token, content=content, headers={"Content-Type": "application/json"}
    )

    assert status == expected
    assert _tcnu_spy == []
    assert await _tcnu_units(_tcnu_maker) == {}


async def test_a_replayed_delivery_is_one_notice(
    client: AsyncClient,
    _tcnu_maker: async_sessionmaker[AsyncSession],
    _tcnu_spy: list[Any],
) -> None:
    source, token = await _tcnu_cad(_tcnu_maker)
    body = {"documentId": "dA", "messageId": "same", "event": _TCNU_EVENT}

    for _ in range(3):
        assert await _tcnu_post(client, source.id, token, json=body) == 204

    assert _tcnu_spy == [(source.id, ("dA",), "webhook")]


async def test_a_delivery_past_the_delivery_limiter_marks_its_unit_and_spends_nothing(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    _tcnu_maker: async_sessionmaker[AsyncSession],
    _tcnu_spy: list[Any],
    _tcnu_pool: AsyncMock,
) -> None:
    """P8b r3 [0] (workspace.md, the six starters): the generation bump is committed before the
    limiter, so its notice is still recorded (a mark of its one tracked unit, no policy chosen);
    nothing is queued and no connector call is made."""
    monkeypatch.setattr(webhooks_router, "WEBHOOK_DELIVERIES_PER_DAY", 0)
    source, token = await _tcnu_cad(_tcnu_maker)

    with _tcnu_catch_all() as router:
        status = await _tcnu_post(
            client, source.id, token,
            json={"documentId": "dA", "messageId": "m1", "event": _TCNU_EVENT},
        )  # fmt: skip
    assert router.calls.call_count == 0

    assert status == 204
    assert _tcnu_spy == [(source.id, ("dA",), "webhook")]
    assert await _tcnu_units(_tcnu_maker) == {(source.id, "dA"): (True, None)}
    _tcnu_pool.enqueue_job.assert_not_awaited()


async def test_a_payload_with_no_document_marks_every_unit_and_syncs_nothing_under_tell_me(
    client: AsyncClient,
    _tcnu_maker: async_sessionmaker[AsyncSession],
    _tcnu_spy: list[Any],
    _tcnu_pool: AsyncMock,
) -> None:
    source, token = await _tcnu_cad(_tcnu_maker, rows=("dB",))

    with _tcnu_catch_all() as router:
        status = await _tcnu_post(
            client, source.id, token, json={"messageId": "m1", "event": _TCNU_EVENT}
        )
    assert router.calls.call_count == 0

    assert status == 204
    assert _tcnu_spy == [(source.id, None, "webhook")]
    assert await _tcnu_units(_tcnu_maker) == {
        (source.id, ""): (True, None),
        (source.id, "dB"): (True, None),
    }
    _tcnu_pool.enqueue_job.assert_not_awaited()


async def test_nothing_a_notice_carries_chooses_a_policy_a_unit_or_a_spend(
    client: AsyncClient,
    _tcnu_maker: async_sessionmaker[AsyncSession],
    _tcnu_pool: AsyncMock,
) -> None:
    source, token = await _tcnu_cad(_tcnu_maker)
    body = {
        "documentId": "dA", "messageId": "m1", "event": _TCNU_EVENT, "policy": "automatic",
        "sync_policy": "automatic", "unit_key": "dB", "unit_keys": ["dB", "dZ"], "force": True,
    }  # fmt: skip

    with _tcnu_catch_all() as router:
        status = await _tcnu_post(client, source.id, token, json=body)
    assert router.calls.call_count == 0

    assert status == 204
    assert await _tcnu_units(_tcnu_maker) == {(source.id, "dA"): (True, None)}
    _tcnu_pool.enqueue_job.assert_not_awaited()


# ------------------------------------------------------------------------------ the companion


def _tcnu_bridge(project: Project, user: User) -> BridgeSession:
    async def _send(_: str) -> None: ...

    async def _close(_: int) -> None: ...

    now = datetime.now(UTC)
    return BridgeSession(
        session_id=f"s-{user.id}", user_id=user.id, team_id=project.team_id,
        project_id=project.id, companion_instance_id="c1", companion_version="1",
        protocol_version=1, connected_at=now, token_exp=now, inventory=(), send=_send,
        close=_close, max_inflight=1, may_write=True,
    )  # fmt: skip


async def test_a_companion_frame_marks_only_its_own_persons_local_sources(
    monkeypatch: pytest.MonkeyPatch,
    _tcnu_maker: async_sessionmaker[AsyncSession],
    _tcnu_spy: list[Any],
) -> None:
    synced: list[uuid.UUID] = []

    async def fake_sync(**kwargs: Any) -> None:
        synced.append(kwargs["source_id"])

    monkeypatch.setattr(worker, "execute_source_sync", fake_sync)
    async with _tcnu_maker() as db:
        project = await _tcnu_project(db)
        alice, bob = (
            User(supabase_user_id=f"sb-{who}-{uuid.uuid4()}", email=f"{who}-{uuid.uuid4()}@x.test")
            for who in ("alice", "bob")
        )
        db.add_all([alice, bob])
        await db.flush()
        sources = {
            user.id: Source(
                project_id=project.id,
                team_id=project.team_id,
                type=SourceType.LOCAL,
                name="local",
                status=SourceStatus.CONNECTED,
                config={"machine_id": "c1"},
                created_by=user.id,
            )  # fmt: skip
            for user in (alice, bob)
        }
        db.add_all(list(sources.values()))
        await db.commit()
    state = SimpleNamespace(sessionmaker=_tcnu_maker, connector_registry=None, secret_store=None)

    await bridge_router._resync_local_sources(state, _tcnu_bridge(project, bob))
    await drain_pending_publishes()

    bobs = sources[bob.id].id
    assert synced == [bobs]
    assert _tcnu_spy == [(bobs, None, "companion")]
    assert await _tcnu_units(_tcnu_maker) == {(bobs, ""): (True, None)}
