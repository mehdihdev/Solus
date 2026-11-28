"""SOLUSDEV-330 P8-26: the unit through the sync path (spec 1.21, every hop).

`enqueue_sync(..., unit_key=...)` checks the unit against the source the SERVER holds before a
job is recorded, then hands it by keyword through the dispatch, the ARQ job's eighth parameter,
`execute_source_sync`, `_run_with_scene` (and the scene refresh's `prepare`), `_run` and
`run_sync`. There the connector sees a narrowed COPY of the config and the unit's cursor entries;
the result is applied only under the unit's prefix and the cursor is merged, so another unit's
rows and cursor entries, and the stored config, are untouched. A unit the connector cannot narrow
never becomes a whole-source sync. Calls are counted at the respx router over every host; no real
connector call is made.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, Final, cast
from unittest.mock import AsyncMock, Mock

import pytest
import respx
import test_scene_cad_refresh as _tusp_cad
from conftest import FakeGitHub
from conftest import requires_occt as _tusp_occt
from fastapi import BackgroundTasks, Response
from fixtures.onshape_fake import FakeOnshape, Meter
from solus_api.connectors import worker
from solus_api.connectors.contracts import (
    AuthKind,
    Connector,
    Domain,
    EntityOut,
    SyncContext,
    SyncResult,
)
from solus_api.connectors.onshape import PROJECTION_VERSION, OnshapeConnector
from solus_api.connectors.quota import CallLabel
from solus_api.connectors.registry import ConnectorContext, ConnectorFactory, ConnectorRegistry
from solus_api.connectors.runtime import apply_sync_result, refresh_secret_ref, run_sync
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.core.errors import APIError
from solus_api.deps import ProjectContext
from solus_api.models import (
    AccountConnection,
    ConnectionStatus,
    GraphEntity,
    Job,
    JobStatus,
    Project,
    Role,
    Source,
    SourceStatus,
    SourceType,
    Sync,
    SyncTrigger,
    Team,
    User,
)
from solus_api.routers import sources
from solus_api.services.node_sync import node_sync_service
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.requests import Request

_TUSP_REQUIRES_OCCT: pytest.MarkDecorator = _tusp_occt  # typed: the conftest mark is untyped
_TUSP_CONFIG: Final[dict[str, Any]] = {"documents": ["dA", "dB"]}
_TUSP_B_MV: Final = "bbbbbbbbbbbb"
_TUSP_OLD_MV: Final = "000000000000"
_TUSP_B_ROWS: Final = ("dB:document", "dB:e9:p1")

scene = _tusp_cad.scene  # the CAD scene fixture: a model bound to document `doc`
_tusp_bind: Any = _tusp_cad.bind


class _TuspSpy(OnshapeConnector):
    """The CAD connector, recording the config and cursor each call received."""

    def __init__(self) -> None:
        super().__init__(client_id="cid", client_secret="sec", poll_interval=0.0)
        self.seen: list[tuple[str, list[str], list[str]]] = []

    def _record(self, step: str, ctx: SyncContext) -> None:
        cursored = ctx.cursor.get("microversions") or {}
        self.seen.append((step, list(ctx.config["documents"]), sorted(cursored)))

    async def detect_changes(self, ctx: SyncContext) -> bool:
        self._record("detect", ctx)
        return await super().detect_changes(ctx)

    async def sync(self, ctx: SyncContext) -> SyncResult:
        self._record("sync", ctx)
        return await super().sync(ctx)


class _TuspStopError(Exception):
    """Raised by a capturing factory once it has seen the context."""


# conftest is `follow_imports = "skip"` (pyproject: two test dirs ship a `conftest`), so its
# classes read as Any to mypy.
class _TuspGit(FakeGitHub):  # type: ignore[misc]  # FakeGitHub is Any: conftest is skipped
    """A connector with no unit hook: its unit is the whole source."""

    syncs = 0

    async def sync(self, ctx: SyncContext) -> SyncResult:
        type(self).syncs += 1
        result: SyncResult = await super().sync(ctx)
        return result


@pytest.fixture
def _tusp_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def _tusp_onshape() -> AsyncIterator[tuple[FakeOnshape, Meter]]:
    fake = FakeOnshape(poll_depth=0)
    async with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=fake)
        yield fake, Meter(router)
    assert fake.unhandled == []


@pytest.fixture
def _tusp_quiet_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """The route's activity and event rows are not this card's subject, and no public callback
    base is ambient (the webhook lifecycle records its own state whatever the unit)."""
    monkeypatch.setattr(sources, "record_activity", Mock())
    monkeypatch.setattr(sources, "emit_event", Mock())
    monkeypatch.setattr(worker, "_ambient_callback_base", lambda _provider: None)


def _tusp_part(key: str) -> EntityOut:
    return EntityOut(source_key=key, type="part", domain=Domain.MECHANICAL, name=key)


def _tusp_cursor(a_mv: str) -> dict[str, Any]:
    return {
        "microversions": {"dA": a_mv, "dB": _TUSP_B_MV},
        "workspaces": {"dA": "w1", "dB": "wB"},
        "projection_version": PROJECTION_VERSION,
    }


async def _tusp_source(
    maker: async_sessionmaker[AsyncSession],
    *,
    kind: SourceType = SourceType.ONSHAPE,
    cursor: dict[str, Any] | None = None,
) -> Source:
    async with maker() as db:
        team = Team(name="T")
        db.add(team)
        await db.flush()
        project = Project(team_id=team.id, name="P")
        db.add(project)
        await db.flush()
        source = Source(
            project_id=project.id, team_id=team.id, type=kind, name="cad",
            status=SourceStatus.CONNECTED, config=dict(_TUSP_CONFIG),
            cursor=cursor or {}, secret_ref=f"source/{uuid.uuid4()}/x",
            account_external_id="acct-a",
        )  # fmt: skip
        db.add(source)
        await db.flush()
        b_rows = [_tusp_part(key) for key in _TUSP_B_ROWS]
        await apply_sync_result(db, source, SyncResult(entities=b_rows))
        await db.commit()
        return source


def _tusp_registry(spy: OnshapeConnector | None = None) -> ConnectorRegistry:
    registry = ConnectorRegistry()
    registry.register("onshape", lambda: OnshapeConnector(client_id="c", client_secret="s"))
    registry.register("github", _TuspGit)
    if spy is not None:
        registry.register_scoped("onshape", lambda _ctx: spy)
    return registry


async def _tusp_secrets(source: Source) -> InMemorySecretStore:
    secrets = InMemorySecretStore()
    assert source.secret_ref is not None
    await secrets.put(source.secret_ref, "tok")
    await secrets.put(refresh_secret_ref(source.secret_ref), "rt")
    return secrets


async def _tusp_enqueue(
    maker: async_sessionmaker[AsyncSession],
    source: Source,
    registry: ConnectorRegistry,
    secrets: InMemorySecretStore,
    unit_key: str | None,
) -> uuid.UUID:
    """The ordinary enqueue, inline (`SOLUS_SYNC_INLINE`): the job runs before it returns. The
    caller is a member who owns the source's CONNECTED account connection (the spend rule)."""
    state = SimpleNamespace(sessionmaker=maker, connector_registry=registry, secret_store=secrets)
    settings: Any = SimpleNamespace(sync_inline=True, redis_url=None)
    async with maker() as db:
        row = await db.get(Source, source.id)
        assert row is not None
        user = User(supabase_user_id=f"sb-{uuid.uuid4()}", email="o@x.test")
        db.add(user)
        await db.flush()
        connection = AccountConnection(
            user_id=user.id, provider=row.type, status=ConnectionStatus.CONNECTED
        )
        db.add(connection)
        await db.flush()
        row.connection_id = connection.id
        await db.flush()
        ctx = SimpleNamespace(
            project=SimpleNamespace(id=source.project_id),
            team=SimpleNamespace(id=source.team_id),
            user=SimpleNamespace(id=user.id),
            membership=SimpleNamespace(role=Role.MEMBER),
        )
        request = cast(Request, SimpleNamespace(app=SimpleNamespace(state=state)))
        return await sources.enqueue_sync(
            db, cast(ProjectContext, ctx), row, request, BackgroundTasks(), settings, Response(),
            unit_key=unit_key,
        )  # fmt: skip


async def _tusp_snapshot(
    maker: async_sessionmaker[AsyncSession], source_id: uuid.UUID, prefix: str
) -> list[tuple[Any, ...]]:
    async with maker() as db:
        rows = await db.scalars(
            select(GraphEntity)
            .where(GraphEntity.source_id == source_id, GraphEntity.external_ref.like(f"{prefix}%"))
            .order_by(GraphEntity.external_ref)
        )
        return [
            (r.id, r.external_ref, r.name, r.version, r.attrs, r.deleted_at, r.updated_at)
            for r in rows
        ]


async def _tusp_config_text(maker: async_sessionmaker[AsyncSession], source_id: uuid.UUID) -> str:
    async with maker() as db:
        stored = await db.scalar(
            text("SELECT config::text FROM sources WHERE id = :id"), {"id": source_id}
        )
    return str(stored)


async def _tusp_syncs(maker: async_sessionmaker[AsyncSession], source_id: uuid.UUID) -> list[Sync]:
    async with maker() as db:
        return list(await db.scalars(select(Sync).where(Sync.source_id == source_id)))


async def _tusp_count(maker: async_sessionmaker[AsyncSession], model: Any) -> int:
    async with maker() as db:
        return int(await db.scalar(select(func.count()).select_from(model)) or 0)


# ------------------------------------------------------------------ a unit sync, end to end


@_TUSP_REQUIRES_OCCT
async def test_a_unit_sync_reads_applies_and_cursors_only_its_document(
    _tusp_onshape: tuple[FakeOnshape, Meter],
    _tusp_maker: async_sessionmaker[AsyncSession],
    _tusp_quiet_events: None,
) -> None:
    fake, meter = _tusp_onshape
    source = await _tusp_source(_tusp_maker, cursor=_tusp_cursor(_TUSP_OLD_MV))
    spy = _TuspSpy()
    secrets = await _tusp_secrets(source)
    b_before = await _tusp_snapshot(_tusp_maker, source.id, "dB:")
    config_before = await _tusp_config_text(_tusp_maker, source.id)
    meter.reset()

    await _tusp_enqueue(_tusp_maker, source, _tusp_registry(spy), secrets, "dA")

    (sync,) = await _tusp_syncs(_tusp_maker, source.id)
    assert (sync.status, sync.unit_key, sync.unchanged) == (JobStatus.SUCCEEDED, "dA", False)
    assert sync.errors == []
    urls = [str(call.request.url) for call in meter.router.calls]
    assert meter.counted > 0
    assert all("dB" not in url for url in urls)
    assert all("/d/dA/" in url for url in urls if "/d/" in url)
    assert spy.seen == [("detect", ["dA"], ["dA"]), ("sync", ["dA"], ["dA"])]
    assert await _tusp_snapshot(_tusp_maker, source.id, "dB:") == b_before
    assert await _tusp_snapshot(_tusp_maker, source.id, "dA:")  # the unit landed
    assert await _tusp_config_text(_tusp_maker, source.id) == config_before
    async with _tusp_maker() as db:
        row = await db.get(Source, source.id)
        assert row is not None and row.status is SourceStatus.CONNECTED
        assert row.cursor["microversions"] == {"dA": fake.microversion, "dB": _TUSP_B_MV}
        assert row.cursor["workspaces"]["dB"] == "wB"


@_TUSP_REQUIRES_OCCT
async def test_a_whole_source_sync_runs_as_before_and_records_no_unit(
    _tusp_onshape: tuple[FakeOnshape, Meter],
    _tusp_maker: async_sessionmaker[AsyncSession],
    _tusp_quiet_events: None,
) -> None:
    source = await _tusp_source(_tusp_maker, cursor=_tusp_cursor(_TUSP_OLD_MV))
    spy = _TuspSpy()

    await _tusp_enqueue(_tusp_maker, source, _tusp_registry(spy), await _tusp_secrets(source), None)

    (sync,) = await _tusp_syncs(_tusp_maker, source.id)
    assert (sync.status, sync.unit_key, sync.unchanged) == (JobStatus.SUCCEEDED, None, False)
    assert spy.seen[-1] == ("sync", ["dA", "dB"], ["dA", "dB"])


@pytest.mark.parametrize("unit_key", ["dA", None])
async def test_a_sync_skipped_as_unchanged_writes_unchanged(
    unit_key: str | None,
    _tusp_onshape: tuple[FakeOnshape, Meter],
    _tusp_maker: async_sessionmaker[AsyncSession],
    _tusp_quiet_events: None,
) -> None:
    fake, _ = _tusp_onshape
    cursor = _tusp_cursor(fake.microversion)
    cursor["microversions"]["dB"] = fake.microversion
    source = await _tusp_source(_tusp_maker, cursor=cursor)
    spy = _TuspSpy()

    await _tusp_enqueue(
        _tusp_maker, source, _tusp_registry(spy), await _tusp_secrets(source), unit_key
    )

    (sync,) = await _tusp_syncs(_tusp_maker, source.id)
    assert (sync.status, sync.unit_key, sync.unchanged) == (JobStatus.SUCCEEDED, unit_key, True)
    assert [step for step, _, _ in spy.seen] == ["detect"]


# ------------------------------------------------------------------ refusals


@pytest.mark.parametrize("unit_key", ["dZ", "../x", ""])
async def test_an_untracked_unit_is_refused_before_a_job_and_any_call(
    unit_key: str,
    _tusp_onshape: tuple[FakeOnshape, Meter],
    _tusp_maker: async_sessionmaker[AsyncSession],
    _tusp_quiet_events: None,
) -> None:
    _, meter = _tusp_onshape
    source = await _tusp_source(_tusp_maker)
    meter.reset()

    with pytest.raises(APIError) as refused:
        await _tusp_enqueue(
            _tusp_maker, source, _tusp_registry(_TuspSpy()), InMemorySecretStore(), unit_key
        )

    assert (refused.value.status_code, refused.value.code) == (409, "unit_not_tracked")
    assert unit_key not in refused.value.message or not unit_key
    assert await _tusp_count(_tusp_maker, Job) == 0
    assert await _tusp_count(_tusp_maker, Sync) == 0
    assert meter.router.calls.call_count == 0


async def test_a_unit_of_a_source_with_no_unit_hook_is_refused_never_run_whole(
    _tusp_maker: async_sessionmaker[AsyncSession], _tusp_quiet_events: None
) -> None:
    source = await _tusp_source(_tusp_maker, kind=SourceType.GITHUB)
    _TuspGit.syncs = 0

    with pytest.raises(APIError) as refused:
        await _tusp_enqueue(_tusp_maker, source, _tusp_registry(), InMemorySecretStore(), "dA")

    assert (refused.value.status_code, refused.value.code) == (409, "unit_not_tracked")
    assert await _tusp_count(_tusp_maker, Job) == 0
    assert _TuspGit.syncs == 0


@pytest.mark.parametrize("kind", [SourceType.GITHUB, SourceType.ONSHAPE])
async def test_run_sync_fails_a_unit_it_cannot_narrow_and_makes_no_call(
    kind: SourceType,
    _tusp_onshape: tuple[FakeOnshape, Meter],
    _tusp_maker: async_sessionmaker[AsyncSession],
) -> None:
    """The second check: a unit dropped from the selection after the job was queued."""
    _, meter = _tusp_onshape
    source = await _tusp_source(_tusp_maker, kind=kind, cursor=_tusp_cursor(_TUSP_OLD_MV))
    async with _tusp_maker() as db:
        job = Job(project_id=source.project_id, team_id=source.team_id, kind="sync")
        db.add(job)
        await db.commit()
    connector = _TuspGit() if kind is SourceType.GITHUB else _TuspSpy()
    _TuspGit.syncs = 0
    meter.reset()

    sync_id = await run_sync(
        source_id=source.id, sessionmaker=_tusp_maker, connector=connector,
        secret_store=InMemorySecretStore(), job_id=job.id, unit_key="dZ",
    )  # fmt: skip

    async with _tusp_maker() as db:
        sync = await db.get(Sync, sync_id)
        stored_job = await db.get(Job, job.id)
        row = await db.get(Source, source.id)
    assert sync is not None and stored_job is not None and row is not None
    assert (sync.status, sync.unit_key) == (JobStatus.FAILED, "dZ")
    assert stored_job.status is JobStatus.FAILED
    assert stored_job.error is not None and stored_job.error["code"] == "unit_not_tracked"
    assert row.status is SourceStatus.CONNECTED  # only this request was stale
    assert row.cursor == _tusp_cursor(_TUSP_OLD_MV)
    assert meter.router.calls.call_count == 0
    assert _TuspGit.syncs == 0 and getattr(connector, "seen", []) == []


# ------------------------------------------------------------------ the hops


def _tusp_route_world(
    monkeypatch: pytest.MonkeyPatch, redis_url: str | None
) -> tuple[Any, Any, AsyncMock, AsyncMock, Any]:
    actor = uuid.uuid4()
    source = SimpleNamespace(id=uuid.uuid4(), type=SourceType.ONSHAPE, config=dict(_TUSP_CONFIG))
    ctx = SimpleNamespace(
        project=SimpleNamespace(id=uuid.uuid4()),
        team=SimpleNamespace(id=uuid.uuid4()),
        user=SimpleNamespace(id=actor),
    )
    session = SimpleNamespace(
        add=lambda job: setattr(job, "id", uuid.uuid4()), flush=AsyncMock(), commit=AsyncMock()
    )
    monkeypatch.setattr(sources, "record_activity", Mock())
    monkeypatch.setattr(sources, "emit_event", Mock())
    pool = SimpleNamespace(enqueue_job=AsyncMock())
    monkeypatch.setattr(sources, "_arq_pool", AsyncMock(return_value=pool))
    run = AsyncMock()
    monkeypatch.setattr(sources, "_run_inline", run)
    spend = AsyncMock()  # the spend rule's own tests are the node-sync files: here it must run
    monkeypatch.setattr(node_sync_service, "refuse_unless_spender", spend)
    app = SimpleNamespace(state=SimpleNamespace(connector_registry=_tusp_registry()))
    settings = SimpleNamespace(sync_inline=False, redis_url=redis_url)
    return (session, ctx, source, app, settings), actor, pool.enqueue_job, run, spend


async def test_the_arq_enqueue_carries_the_unit_as_a_keyword(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (session, ctx, source, app, settings), actor, enqueue, run, spend = _tusp_route_world(
        monkeypatch, "redis://localhost:6379/0"
    )
    request = cast(Request, SimpleNamespace(app=app))
    job = await sources.enqueue_sync(
        session, ctx, source, request, BackgroundTasks(), settings, Response(),
        unit_key="dA",
    )  # fmt: skip
    spend.assert_awaited_once()
    enqueue.assert_awaited_once_with(
        "sync_source", str(source.id), str(job), str(actor), unit_key="dA"
    )
    run.assert_not_awaited()


async def test_a_background_inline_run_carries_the_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    (session, ctx, source, app, settings), actor, enqueue, run, spend = _tusp_route_world(
        monkeypatch, None
    )
    background = BackgroundTasks()
    request = cast(Request, SimpleNamespace(app=app))
    job = await sources.enqueue_sync(
        session, ctx, source, request, background, settings, Response(),
        unit_key="dA",
    )  # fmt: skip
    spend.assert_awaited_once()
    await background()
    run.assert_awaited_once_with(app, source.id, job, acting_user_id=actor, unit_key="dA")
    enqueue.assert_not_awaited()


async def test_sync_source_takes_the_unit_eighth_and_a_quiet_sweep_job_runs_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert list(inspect.signature(worker.sync_source).parameters)[7] == "unit_key"
    execute = AsyncMock(return_value=None)
    monkeypatch.setattr(worker, "execute_source_sync", execute)
    monkeypatch.setattr(worker, "_queue_expired", AsyncMock(return_value=False))
    monkeypatch.setattr(worker, "_queued_sync_trigger", AsyncMock(return_value=SyncTrigger.MANUAL))
    monkeypatch.setattr(worker, "quiet_wait_seconds", AsyncMock(return_value=0))
    ctx: dict[str, Any] = {"sessionmaker": object(), "registry": object(), "secret_store": None}
    source_id, job_id, actor = (str(uuid.uuid4()) for _ in range(3))

    await worker.sync_source(ctx, source_id, job_id, actor, unit_key="dA")
    await worker.sync_source(ctx, source_id, quiet=True)

    first, second = (call.kwargs for call in execute.await_args_list)
    assert (first["unit_key"], first["source_id"]) == ("dA", uuid.UUID(source_id))
    assert second["unit_key"] is None


async def test_scoped_connector_for_builds_the_context_execute_source_sync_built(
    _tusp_maker: async_sessionmaker[AsyncSession],
) -> None:
    source = await _tusp_source(_tusp_maker)
    seen: list[ConnectorContext] = []

    def capture(ctx: ConnectorContext) -> OnshapeConnector:
        seen.append(ctx)
        raise _TuspStopError

    registry = _tusp_registry()
    registry.register_scoped("onshape", capture)
    actor = uuid.uuid4()
    with pytest.raises(_TuspStopError):
        await worker.execute_source_sync(
            sessionmaker=_tusp_maker, registry=registry, secret_store=InMemorySecretStore(),
            source_id=source.id, acting_user_id=actor, unit_key="dA",
        )  # fmt: skip
    with pytest.raises(_TuspStopError):
        worker.scoped_connector_for(
            source, registry, trigger=SyncTrigger.MANUAL, label=None, acting_user_id=actor
        )
    built, extracted = seen
    assert built == extracted
    assert built == ConnectorContext(
        project_id=source.project_id,
        team_id=source.team_id,
        acting_user_id=actor,
        account_ref="acct-a",
        onshape_application=None,
        purpose=worker._PURPOSES[SyncTrigger.MANUAL],
        label=worker._TRIGGER_LABELS[SyncTrigger.MANUAL],
    )
    labelled = SimpleNamespace(**{**vars(source), "account_external_id": None})
    with pytest.raises(_TuspStopError):
        worker.scoped_connector_for(
            cast(Source, labelled),
            registry,
            trigger=SyncTrigger.SCHEDULED,
            label=cast(CallLabel, "probe"),  # a label of the test's own, carried as given
        )
    assert (seen[-1].account_ref, seen[-1].label, seen[-1].acting_user_id) == (
        f"source:{source.id}",
        "probe",
        None,
    )
    assert seen[-1].purpose == worker._PURPOSES[SyncTrigger.SCHEDULED]


# ------------------------------------------------------------------ the scene refresh (A16)


class _TuspScenes:
    """A connector that shows its exports and holds units: one document per unit."""

    provider = "onshape"
    auth_kind = AuthKind.NONE

    def __init__(self) -> None:
        self.scene_export_observer: Any = None

    def narrow_config(self, config: dict[str, Any], unit_key: str) -> dict[str, Any]:
        if unit_key not in config.get("documents", []):
            raise ValueError("the source does not track this unit")
        return {**config, "documents": [unit_key]}

    def merge_cursor(
        self, old: dict[str, Any], new: dict[str, Any], unit_key: str
    ) -> dict[str, Any]:
        return {**old, **new}

    def unit_key_prefix(self, unit_key: str) -> str:
        return f"{unit_key}:"

    async def sync(self, ctx: SyncContext) -> SyncResult:
        if self.scene_export_observer is not None:
            self.scene_export_observer("doc", "element", "r1", "captured")
        attrs = {
            "is_assembly": False,
            "document_id": "doc",
            "element_id": "element",
            "observed_microversion": "r1",
        }
        leaf = EntityOut(
            source_key="doc:element:shape", type="part", domain=Domain.MECHANICAL,
            name="CAD leaf", properties=attrs,
        )  # fmt: skip
        return SyncResult(entities=[leaf], cursor={"doc": "r1"})


async def test_a_unit_sync_refreshes_its_scene_instead_of_failing_it(
    client: Any,
    alice_headers: dict[str, str],
    db: AsyncSession,
    app: Any,
    scene: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A16: the plan carries the unit and `_begin_sync` records it, so `complete` matches the
    sync to the plan; without either, every refresh of a unit sync ends in the error state."""
    from solus_api.livebench.scene import cad_refresh

    async def parse(*_args: Any) -> dict[str, Any]:
        return {"shape": {"vertices": [0, 0, 0, 1, 0, 0, 0, 1, 0]}}

    monkeypatch.setattr(cad_refresh, "tessellate_isolated", parse)
    base, source, _, _, _ = scene
    await _tusp_bind(client, alice_headers, scene)
    connector = _TuspScenes()
    registry = ConnectorRegistry()
    registry.register("onshape", cast(ConnectorFactory, _TuspScenes))  # the unit hooks only
    registry.register_scoped("onshape", lambda _ctx: cast(Connector, connector))
    maker = async_sessionmaker(db.bind, expire_on_commit=False)

    sync_id = await worker.execute_source_sync(
        sessionmaker=maker, registry=registry, secret_store=InMemorySecretStore(),
        source_id=source.id, artifact_store=app.state.artifact_store, unit_key="doc",
    )  # fmt: skip

    async with maker() as session:
        sync = await session.get(Sync, sync_id)
    assert sync is not None and (sync.status, sync.unit_key) == (JobStatus.SUCCEEDED, "doc")
    models = (await client.get(base + "/models", headers=alice_headers)).json()["data"]["models"]
    assert models[0]["refresh_status"] == "current"
