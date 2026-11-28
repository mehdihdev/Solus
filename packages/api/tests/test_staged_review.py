"""SOLUSDEV-330 P8-30: Review changes, a staged sync (spec 1.22; docs/api/workspace.md
"Review changes: a staged sync").

A review spends the provider's calls once (counted at the recorded fixture's respx router), keeps
the `SyncResult` instead of applying it, and writes no graph row; Apply lands it through
`runtime.commit_staged_sync` with no call. The connector a review runs is built only by
`worker.scoped_connector_for`. Reviews run in this process: one a person, two at once.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Final, cast

import pytest
import respx
from conftest import FakeGitHub, add_member, bearer, me
from conftest import requires_occt as _tsr_occt
from fastapi import FastAPI
from fixtures.onshape_fake import FakeOnshape, Meter
from httpx import AsyncClient
from solus_api.connectors import worker
from solus_api.connectors.contracts import (
    Domain,
    EntityOut,
    RelationOut,
    SyncContext,
    SyncResult,
)
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.registry import ConnectorRegistry
from solus_api.connectors.runtime import apply_sync_result
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.core.config import Settings
from solus_api.graph.edges import write_edge
from solus_api.linking.linker import RELATION_SAME_AS
from solus_api.models import (
    DataEvent,
    GraphEdge,
    GraphEntity,
    JobStatus,
    NodeSyncReview,
    Source,
    SourceStatus,
    SourceSyncUnit,
    Sync,
    SyncTrigger,
    User,
    utcnow,
)
from solus_api.services.node_sync import (
    node_sync_routes,
    node_sync_service,
    staged_apply,
    staged_review,
)
from solus_api.services.node_sync import sync_units as su
from solus_contracts.relations import EdgeEvidence, EvidenceKind
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_node_sync_routes import _tnsr_world, _TnsrWorld

_TSR_REQUIRES_OCCT: pytest.MarkDecorator = _tsr_occt  # typed: the conftest mark is untyped
_TSR_WAIT: Final = 30.0  # seconds any wait of this file may take
_TSR_CAROL: Final = {"sub": "00000000-0000-0000-0000-0000000ca301", "email": "carol@example.com"}
_TSR_DOC: Final = {"document_id": "dA", "element_id": "e1", "is_assembly": False}


# ------------------------------------------------------------------ the staged connectors


@dataclass
class _TsrPlan:
    """What a stub connector's `sync` answers, and an optional gate it waits at first."""

    result: SyncResult = field(default_factory=SyncResult)
    gate: asyncio.Event | None = None
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    configs: list[dict[str, Any]] = field(default_factory=list)

    async def run(self, ctx: SyncContext) -> SyncResult:
        self.configs.append(dict(ctx.config))
        self.entered.set()
        if self.gate is not None:
            await asyncio.wait_for(self.gate.wait(), _TSR_WAIT)
        return self.result


class _TsrCad(OnshapeConnector):
    """The CAD connector (its unit and cost hooks), whose `sync` answers a plan: no call."""

    def __init__(self, plan: _TsrPlan) -> None:
        super().__init__(client_id="c", client_secret="s", poll_interval=0.0)
        self.plan = plan

    async def sync(self, ctx: SyncContext) -> SyncResult:
        return await self.plan.run(ctx)


class _TsrGit(FakeGitHub):  # type: ignore[misc]  # conftest is untyped
    """A free code host whose `sync` answers a plan."""

    def __init__(self, plan: _TsrPlan) -> None:
        self.plan = plan

    async def sync(self, ctx: SyncContext) -> SyncResult:
        return await self.plan.run(ctx)


def _tsr_registry(
    cad: OnshapeConnector | None = None, git: FakeGitHub | None = None
) -> ConnectorRegistry:
    """Plain factories for both types; the scoped ones answer the given connectors."""
    registry = ConnectorRegistry()
    registry.register("onshape", lambda: OnshapeConnector(client_id="c", client_secret="s"))
    registry.register("github", FakeGitHub)
    if cad is not None:
        registry.register_scoped("onshape", lambda _ctx: cad)
    if git is not None:
        registry.register_scoped("github", lambda _ctx: git)
    return registry


# ---------------------------------------------------------------------------- fixtures


@dataclass
class _TsrSpy:
    """Every `scoped_connector_for` call (its trigger) and every `create_scoped` call."""

    built: list[SyncTrigger] = field(default_factory=list)
    scoped: list[str] = field(default_factory=list)


@pytest.fixture
def _tsr_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def _tsr_runner(app: FastAPI) -> AsyncIterator[staged_review.ReviewRunner]:
    """The app's review runner; every review a test starts is ended and awaited here."""
    runner = staged_review.review_runner(app.state)
    yield runner
    await asyncio.wait_for(runner.aclose(), _TSR_WAIT)


@pytest.fixture
def _tsr_events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []

    def record(_session: Any, *, event_type: str, payload: Any = None, **_rest: Any) -> None:
        seen.append((event_type, dict(payload or {})))

    for module in (staged_review, staged_apply, node_sync_service, node_sync_routes):
        monkeypatch.setattr(module, "emit_event", record)
    return seen


@pytest.fixture
def _tsr_spy(monkeypatch: pytest.MonkeyPatch) -> _TsrSpy:
    spy, builder = _TsrSpy(), worker.scoped_connector_for
    create_scoped = ConnectorRegistry.create_scoped

    def build(*args: Any, trigger: SyncTrigger, **kwargs: Any) -> Any:
        spy.built.append(trigger)
        return builder(*args, trigger=trigger, **kwargs)

    def scoped(self: ConnectorRegistry, provider: str, ctx: Any) -> Any:
        spy.scoped.append(provider)
        return create_scoped(self, provider, ctx)

    monkeypatch.setattr(worker, "scoped_connector_for", build)
    monkeypatch.setattr(ConnectorRegistry, "create_scoped", scoped)
    return spy


@pytest.fixture
async def _tsr_onshape() -> AsyncIterator[tuple[FakeOnshape, Meter]]:
    fake = FakeOnshape(poll_depth=0)
    async with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=fake)
        yield fake, Meter(router)
    assert fake.unhandled == []


@pytest.fixture
def _tsr_no_calls() -> Iterator[respx.Router]:
    with respx.mock(assert_all_called=False) as router:
        router.route().respond(500)
        yield router
    assert len(router.calls) == 0, f"a review made {len(router.calls)} call(s)"


# ----------------------------------------------------------------------------- helpers


async def _tsr_wire(app: FastAPI, db: AsyncSession, registry: ConnectorRegistry) -> None:
    """The app reads `registry` and a secret store holding every source's token."""
    secrets = InMemorySecretStore()
    for ref in await db.scalars(select(Source.secret_ref).where(Source.secret_ref.is_not(None))):
        await secrets.put(str(ref), "tok")
    app.state.connector_registry = registry
    app.state.secret_store = secrets


def _tsr_part(key: str, name: str, extra: dict[str, Any] | None = None) -> EntityOut:
    props = {**_TSR_DOC, **(extra or {})}
    return EntityOut(
        source_key=key, type="part", domain=Domain.MECHANICAL, name=name, properties=props
    )


def _tsr_document() -> EntityOut:
    return EntityOut(
        source_key="dA:document", type="cad_document", domain=Domain.MECHANICAL,
        name="Arm document", properties={"document_id": "dA"},
    )  # fmt: skip


def _tsr_placed(at: list[float]) -> RelationOut:
    return RelationOut(
        from_key="dA:e1:p2", to_key="dA:document", type="part_of", properties={"placement": at}
    )


_TSR_LIVE_A: Final = SyncResult(
    entities=[
        _tsr_document(),
        _tsr_part("dA:e1:p1", "bracket"),
        _tsr_part("dA:e1:p2", "arm"),
        _tsr_part("dA:e1:p3", "wrist", {"geometry": {"volume_mm3": 1.0}}),
        _tsr_part("dA:e1:p4", "claw"),
    ],
    relations=[_tsr_placed([0.0, 0.0, 0.0])],
)
#: What the staged sync answers: p1 renamed, p2 moved, p3's geometry, p4 removed, p5 added.
_TSR_STAGED_A: Final = SyncResult(
    entities=[
        _tsr_document(),
        _tsr_part("dA:e1:p1", "bracket v2"),
        _tsr_part("dA:e1:p2", "arm"),
        _tsr_part("dA:e1:p3", "wrist", {"geometry": {"volume_mm3": 2.0}}),
        _tsr_part("dA:e1:p5", "gripper"),
    ],
    relations=[_tsr_placed([1.0, 0.0, 0.0])],
    cursor={"microversions": {"dA": "m2"}},
)


async def _tsr_link(db: AsyncSession, world: _TnsrWorld, name: str, cad_node: uuid.UUID) -> None:
    part = GraphEntity(
        project_id=world.project, kind="part", domain=Domain.ELECTRICAL, origin="manual",
        name=name, attrs={},
    )  # fmt: skip
    db.add(part)
    await db.flush()
    await write_edge(
        db, project_id=world.project, src_id=part.id, dst_id=cad_node,
        relation_type=RELATION_SAME_AS, origin="manual", confidence=1.0, created_by=world.alice,
        evidence=[EdgeEvidence(kind=EvidenceKind.USER_CONFIRMED, ref=str(world.alice))],
    )  # fmt: skip


async def _tsr_world(
    client: AsyncClient, alice: dict[str, str], bob: dict[str, str], db: AsyncSession
) -> _TnsrWorld:
    """P8-29's world, with dA's unit holding p1 to p4 (p2 placed under the document) and one
    visible part linked to each of p2, p3 and p4 (p1 already has two)."""
    world = await _tnsr_world(client, alice, bob, db)
    cad = await db.get(Source, world.cad)
    assert cad is not None
    await apply_sync_result(db, cad, _TSR_LIVE_A, key_prefix="dA:")
    rows = await db.execute(
        select(GraphEntity.external_ref, GraphEntity.id).where(GraphEntity.source_id == cad.id)
    )
    nodes = {str(ref): entity for ref, entity in rows.tuples()}
    for name, key in (("arm motor", "p2"), ("wrist motor", "p3"), ("claw motor", "p4")):
        await _tsr_link(db, world, name, nodes[f"dA:e1:{key}"])
    await db.commit()
    return _TnsrWorld(**{**world.__dict__, "nodes": nodes | world.nodes})


async def _tsr_review(
    client: AsyncClient, world: _TnsrWorld, node: uuid.UUID, headers: dict[str, str]
) -> Any:
    return await client.post(f"{world.base}/entities/{node}/sync/review", headers=headers)


async def _tsr_ready(
    client: AsyncClient,
    runner: staged_review.ReviewRunner,
    world: _TnsrWorld,
    headers: dict[str, str],
) -> dict[str, Any]:
    """Start a review of dA's p1, wait for it, and answer its ReviewOut."""
    started = await _tsr_review(client, world, world.nodes["dA:e1:p1"], headers)
    assert started.status_code == 202, started.text
    assert started.json()["data"]["state"] == "queued"
    await asyncio.wait_for(runner.idle(), _TSR_WAIT)
    review_id = started.json()["data"]["review_id"]
    read = await client.get(f"{world.base}/sync-reviews/{review_id}", headers=headers)
    assert read.status_code == 200, read.text
    data: dict[str, Any] = read.json()["data"]
    return data


async def _tsr_graph(maker: async_sessionmaker[AsyncSession], project: uuid.UUID) -> list[Any]:
    """Every entity and edge row of the project, as plain tuples."""
    async with maker() as db:
        entities = await db.execute(
            select(GraphEntity.id, GraphEntity.name, GraphEntity.version, GraphEntity.attrs,
                   GraphEntity.deleted_at).where(GraphEntity.project_id == project)
            .order_by(GraphEntity.id)
        )  # fmt: skip
        edges = await db.execute(
            select(GraphEdge.id, GraphEdge.attrs, GraphEdge.deleted_at)
            .where(GraphEdge.project_id == project)
            .order_by(GraphEdge.id)
        )
        return [*entities.tuples().all(), *edges.tuples().all()]


async def _tsr_row(maker: async_sessionmaker[AsyncSession], review_id: Any) -> NodeSyncReview:
    async with maker() as db:
        row = await db.get(NodeSyncReview, uuid.UUID(str(review_id)))
        assert row is not None
        return row


async def _tsr_mark(maker: async_sessionmaker[AsyncSession], world: _TnsrWorld) -> None:
    async with maker() as db:
        team = uuid.UUID(world.team)
        db.add(
            SourceSyncUnit(
                project_id=world.project, team_id=team, source_id=world.cad, unit_key="dA",
                changed_at=utcnow() - timedelta(minutes=5), changed_via="webhook",
            )
        )  # fmt: skip
        await db.commit()


# ------------------------------------------------------------- a review, then its Apply


@_TSR_REQUIRES_OCCT
async def test_a_review_spends_the_calls_once_and_apply_spends_none(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_maker: async_sessionmaker[AsyncSession],
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_onshape: tuple[FakeOnshape, Meter],
    _tsr_events: list[tuple[str, dict[str, Any]]],
    _tsr_spy: _TsrSpy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, meter = _tsr_onshape
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    cad = OnshapeConnector(client_id="c", client_secret="s", poll_interval=0.0)
    await _tsr_wire(app, db, _tsr_registry(cad=cad))
    await _tsr_mark(_tsr_maker, world)
    frames: list[uuid.UUID] = []
    queue = su.queue_marks_frame

    def announce(session: AsyncSession, source: Source) -> None:
        frames.append(source.id)
        queue(session, source)

    monkeypatch.setattr(su, "queue_marks_frame", announce)
    before = await _tsr_graph(_tsr_maker, world.project)
    meter.reset()

    review = await _tsr_ready(client, _tsr_runner, world, alice_headers)

    spent = meter.counted
    assert spent > 0
    assert (review["state"], review["unit_key"], review["reason"]) == ("ready", "dA", None)
    assert review["apply"] is None  # never applied: no Apply job to name
    assert review["changes"] is not None and review["entity_id"] == str(world.nodes["dA:e1:p1"])
    assert await _tsr_graph(_tsr_maker, world.project) == before  # no graph row written
    assert (_tsr_spy.built, _tsr_spy.scoped) == ([SyncTrigger.MANUAL], ["onshape"])
    assert ("node.sync_reviewed", {"source_id": str(world.cad), "unit": "dA"}) in _tsr_events
    assert frames == [world.cad]  # the finished review is announced
    row = await _tsr_row(_tsr_maker, review["review_id"])
    assert row.result is not None and row.ready_at is not None and row.expires_at is not None
    assert row.expires_at - row.ready_at == timedelta(seconds=900)
    meter.reset()

    applied = await client.post(
        f"{world.base}/sync-reviews/{review['review_id']}/apply", headers=alice_headers
    )

    assert applied.status_code == 202, applied.text
    assert (meter.attempts, meter.counted) == (0, 0)
    job_id = uuid.UUID(applied.json()["data"]["job_id"])
    async with _tsr_maker() as check:
        sync = await check.scalar(select(Sync).where(Sync.job_id == job_id))
        mark = await check.scalar(select(SourceSyncUnit).where(SourceSyncUnit.unit_key == "dA"))
    assert sync is not None and mark is not None
    assert (sync.status, sync.unit_key, sync.trigger) == (
        JobStatus.SUCCEEDED,
        "dA",
        SyncTrigger.MANUAL,
    )
    assert mark.changed_at is None  # Apply clears the unit's mark
    row = await _tsr_row(_tsr_maker, review["review_id"])
    assert (row.result, row.state) == (None, "applied")
    assert await _tsr_graph(_tsr_maker, world.project) != before
    assert ("node.sync_review_applied", {"source_id": str(world.cad), "unit": "dA"}) in _tsr_events
    assert _tsr_spy.built == [SyncTrigger.MANUAL]  # Apply built no connector


async def test_changes_list_used_by_first_with_their_words(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tsr_world(client, alice_headers, bob_headers, db)
    plan = _TsrPlan(result=_TSR_STAGED_A)
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(plan)))

    review = await _tsr_ready(client, _tsr_runner, world, alice_headers)

    assert [config["documents"] for config in plan.configs] == [["dA"]]  # the narrowed config
    changes = review["changes"]
    words = [(row["name"], row["change"]) for row in changes["used_by"]]
    assert words == [
        ("arm motor", "moved"),
        ("claw motor", "removed"),
        ("elbow servo", "renamed"),
        ("secret servo", "renamed"),
        ("wrist motor", "geometry"),
    ]
    counts = {key: changes[key] for key in ("created", "updated", "deleted", "relations_changed")}
    assert counts == {"created": 1, "updated": 2, "deleted": 1, "relations_changed": 1}
    assert review["calls"] is None  # no counter store in tests: nothing counted


async def _tsr_staged(
    client: AsyncClient,
    app: FastAPI,
    world: _TnsrWorld,
    db: AsyncSession,
    runner: staged_review.ReviewRunner,
    headers: dict[str, str],
) -> dict[str, Any]:
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(_TsrPlan(result=_TSR_STAGED_A))))
    return await _tsr_ready(client, runner, world, headers)


async def test_apply_after_another_sync_of_the_unit_is_stale(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_maker: async_sessionmaker[AsyncSession],
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tsr_world(client, alice_headers, bob_headers, db)
    review = await _tsr_staged(client, app, world, db, _tsr_runner, alice_headers)
    before = await _tsr_graph(_tsr_maker, world.project)
    async with _tsr_maker() as other:
        other.add(
            Sync(
                source_id=world.cad, project_id=world.project, trigger=SyncTrigger.MANUAL,
                status=JobStatus.SUCCEEDED, started_at=utcnow(), finished_at=utcnow(),
                unit_key="dA",
            )
        )  # fmt: skip
        await other.commit()

    applied = await client.post(
        f"{world.base}/sync-reviews/{review['review_id']}/apply", headers=alice_headers
    )

    assert applied.status_code == 409, applied.text
    assert applied.json()["error"]["code"] == "review_stale"
    assert await _tsr_graph(_tsr_maker, world.project) == before


async def test_apply_after_the_units_cursor_changed_is_stale(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_maker: async_sessionmaker[AsyncSession],
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tsr_world(client, alice_headers, bob_headers, db)
    review = await _tsr_staged(client, app, world, db, _tsr_runner, alice_headers)
    async with _tsr_maker() as other:
        cursor = {"microversions": {"dA": "m9", "dB": "b1"}, "workspaces": {"dA": "w", "dB": "w"}}
        await other.execute(update(Source).where(Source.id == world.cad).values(cursor=cursor))
        await other.commit()

    applied = await client.post(
        f"{world.base}/sync-reviews/{review['review_id']}/apply", headers=alice_headers
    )

    assert applied.status_code == 409, applied.text
    assert applied.json()["error"]["code"] == "review_stale"


async def test_a_review_reads_expired_after_its_ttl_and_apply_is_409(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_maker: async_sessionmaker[AsyncSession],
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tsr_world(client, alice_headers, bob_headers, db)
    review = await _tsr_staged(client, app, world, db, _tsr_runner, alice_headers)
    review_id = uuid.UUID(review["review_id"])
    async with _tsr_maker() as other:
        past = utcnow() - timedelta(seconds=1)
        await other.execute(
            update(NodeSyncReview).where(NodeSyncReview.id == review_id).values(expires_at=past)
        )
        await other.commit()

    read = await client.get(f"{world.base}/sync-reviews/{review_id}", headers=alice_headers)
    applied = await client.post(
        f"{world.base}/sync-reviews/{review_id}/apply", headers=alice_headers
    )

    assert read.json()["data"]["state"] == "expired"
    assert (await _tsr_row(_tsr_maker, review_id)).result is None
    assert applied.status_code == 409, applied.text
    assert applied.json()["error"]["code"] == "review_expired"


async def test_a_review_not_ready_cannot_be_applied(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tsr_world(client, alice_headers, bob_headers, db)
    plan = _TsrPlan(result=_TSR_STAGED_A, gate=asyncio.Event())
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(plan)))
    started = await _tsr_review(client, world, world.nodes["dA:e1:p1"], alice_headers)
    review_id = started.json()["data"]["review_id"]
    await asyncio.wait_for(plan.entered.wait(), _TSR_WAIT)

    read = await client.get(f"{world.base}/sync-reviews/{review_id}", headers=alice_headers)
    applied = await client.post(
        f"{world.base}/sync-reviews/{review_id}/apply", headers=alice_headers
    )

    assert read.json()["data"]["state"] == "running"
    assert applied.status_code == 409, applied.text
    assert applied.json()["error"]["code"] == "review_not_ready"
    assert plan.gate is not None
    plan.gate.set()


async def test_a_fetch_cancelled_at_shutdown_ends_failed_and_tells_the_canvas(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_maker: async_sessionmaker[AsyncSession],
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A23 (b): the API's shutdown cancels the fetch blocked in the connector; the review ends
    `failed` (`sync_cancelled`) and its frame is queued, so no panel waits on it."""
    world = await _tsr_world(client, alice_headers, bob_headers, db)
    plan = _TsrPlan(result=_TSR_STAGED_A, gate=asyncio.Event())  # never set: the shutdown ends it
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(plan)))
    frames: list[uuid.UUID] = []
    monkeypatch.setattr(su, "queue_marks_frame", lambda _s, source: frames.append(source.id))
    started = await _tsr_review(client, world, world.nodes["dA:e1:p1"], alice_headers)
    await asyncio.wait_for(plan.entered.wait(), _TSR_WAIT)

    await asyncio.wait_for(_tsr_runner.aclose(), _TSR_WAIT)

    row = await _tsr_row(_tsr_maker, started.json()["data"]["review_id"])
    assert (row.state, row.reason, row.result) == ("failed", "sync_cancelled", None)
    assert frames == [world.cad]


# ------------------------------------------------------------------------------ the purge


async def _tsr_review_row(
    db: AsyncSession, world: _TnsrWorld, source: uuid.UUID, expires_in: int
) -> uuid.UUID:
    row = NodeSyncReview(
        project_id=world.project, team_id=uuid.UUID(world.team), source_id=source,
        unit_key="", entity_id=world.nodes["src/main.py"], user_id=world.alice, state="ready",
        base_cursor_digest="0" * 64, result={"entities": []},
        expires_at=utcnow() + timedelta(seconds=expires_in),
    )  # fmt: skip
    db.add(row)
    await db.flush()
    return row.id


async def test_the_purge_nulls_expired_and_revoked_results_and_keeps_an_errored_sources(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A23 (a): a source whose last sync failed (ERROR) stays its owner's to spend, so the fresh
    result of its review is kept; a revoked (DISCONNECTED) source's is dropped."""
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    expired = await _tsr_review_row(db, world, world.git, -1)
    fresh = await _tsr_review_row(db, world, world.git, 600)
    revoked = await _tsr_review_row(db, world, world.cad, 600)
    for source, status in ((world.cad, SourceStatus.DISCONNECTED), (world.git, SourceStatus.ERROR)):
        await db.execute(update(Source).where(Source.id == source).values(status=status))
    await db.commit()

    purged = await worker.purge_node_sync_reviews({"sessionmaker": _tsr_maker})

    assert purged == 2
    rows = {key: await _tsr_row(_tsr_maker, key) for key in (expired, fresh, revoked)}
    assert [(rows[k].result is None, rows[k].state) for k in (expired, fresh, revoked)] == [
        (True, "expired"),
        (False, "ready"),
        (True, "expired"),
    ]


def test_the_purge_calls_a_source_unconnected_exactly_as_the_spend_rule_does() -> None:
    assert frozenset(staged_review._SR_UNCONNECTED) == su._SU_UNCONNECTED


def test_the_purge_cron_is_registered_hourly(settings: Settings) -> None:
    jobs = worker.build_worker_settings(settings).cron_jobs  # type: ignore[attr-defined]
    (job,) = [job for job in jobs if job.coroutine is worker.purge_node_sync_reviews]
    assert job.minute is not None and len(job.minute) == 1  # once an hour


# ------------------------------------------------------------------- bounds and the rates


async def test_a_result_over_16_mib_fails_review_too_large(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_maker: async_sessionmaker[AsyncSession],
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    blob = "x" * (1024 * 1024)
    big = [_tsr_part(f"dA:e1:b{n}", "big", {"blob": blob}) for n in range(17)]
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(_TsrPlan(result=SyncResult(entities=big)))))

    review = await _tsr_ready(client, _tsr_runner, world, alice_headers)

    assert (review["state"], review["reason"], review["changes"]) == (
        "failed",
        "review_too_large",
        None,
    )
    assert (await _tsr_row(_tsr_maker, review["review_id"])).result is None


async def test_a_second_review_by_the_same_person_while_one_runs_is_409(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    plan = _TsrPlan(gate=asyncio.Event())
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(plan)))
    first = await _tsr_review(client, world, world.nodes["dA:e1:p1"], alice_headers)
    await asyncio.wait_for(plan.entered.wait(), _TSR_WAIT)

    second = await _tsr_review(client, world, world.nodes["dB:e2:p2"], alice_headers)

    assert first.status_code == 202, first.text
    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "review_in_flight"
    assert plan.gate is not None
    plan.gate.set()
    await asyncio.wait_for(_tsr_runner.idle(), _TSR_WAIT)
    third = await _tsr_review(client, world, world.nodes["dB:e2:p2"], alice_headers)
    assert third.status_code == 202, third.text  # the slot is free again


async def test_a_third_review_in_the_process_is_429_with_its_event_committed(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tsr_maker: async_sessionmaker[AsyncSession],
    _tsr_runner: staged_review.ReviewRunner,
    _tsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    carol = bearer(_TSR_CAROL["sub"], _TSR_CAROL["email"])
    await add_member(client, alice_headers, carol, _TSR_CAROL, world.team)
    carol_id = uuid.UUID((await me(client, carol))["id"])
    await db.execute(update(User).where(User.id == carol_id).values(data_collection_consent=True))
    await db.commit()
    gate = asyncio.Event()
    cad, git = _TsrPlan(gate=gate), _TsrPlan(gate=gate)
    await _tsr_wire(app, db, _tsr_registry(cad=_TsrCad(cad), git=_TsrGit(git)))
    alice_run = await _tsr_review(client, world, world.nodes["dA:e1:p1"], alice_headers)
    bob_run = await _tsr_review(client, world, world.nodes["src/main.py"], bob_headers)
    await asyncio.wait_for(asyncio.gather(cad.entered.wait(), git.entered.wait()), _TSR_WAIT)

    refused = await _tsr_review(client, world, world.nodes["src/main.py"], carol)

    assert (alice_run.status_code, bob_run.status_code) == (202, 202)
    assert refused.status_code == 429, refused.text
    assert refused.json()["error"]["code"] == "review_queue_full"
    async with _tsr_maker() as check:
        events = await check.scalars(
            select(DataEvent.payload).where(
                DataEvent.event_type == "rate_limit.exceeded", DataEvent.user_id == carol_id
            )
        )
        reviews = await check.scalar(
            select(func.count())
            .select_from(NodeSyncReview)
            .where(NodeSyncReview.user_id == carol_id)
        )
    assert list(events) == [{"budget": "review_queue_full"}]
    assert reviews == 0
    gate.set()


async def test_the_startup_purge_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    """The API's start awaits the purge: a database that fails then must not stop the API booting
    (as `run_startup_cad_purges` never raises); it is logged and the hourly cron tries again."""

    def _broken() -> Any:
        raise ConnectionRefusedError("database is down")

    caplog.clear()
    assert await staged_review.purge_stored_reviews(cast(Any, _broken)) == 0
    assert any(r.getMessage().startswith("staged review purge failed:") for r in caplog.records)
