"""SOLUSDEV-330 P8-08: sync-time capture of twin meshes (spec 1.12).

A CAD sync that fetches a new export of an element the twin already draws queues that element's
mesh at its new revision, as the system, after the sync's commit; the job then reads the export
from the cache the sync just filled. No call beyond the sync's own: the counts below are taken
at the respx router over every host and compared with the same sync with no twin row. The capture
records ids only, never the STEP text. An element no twin draws is not captured; a sync skipped as
unchanged captures nothing. The scene refresh's capture keeps working beside it.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest
import respx
from conftest import requires_occt as _ttc_occt
from fixtures.onshape_fake import FakeOnshape, Meter
from solus_api.connectors import worker
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.connectors.integration_cache import IntegrationCache
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.registry import ConnectorContext, ConnectorRegistry
from solus_api.connectors.runtime import refresh_secret_ref
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.livebench.scene import cad_refresh
from solus_api.livebench.twin import twin_capture, twin_meshes
from solus_api.models import (
    CadTwinMesh,
    GraphEntity,
    Project,
    Source,
    SourceStatus,
    SourceType,
    SyncTrigger,
    Team,
    utcnow,
)
from solus_api.simulation.model_job import pool_enqueue
from solus_api.storage.artifact_store import LocalArtifactStore
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

#: conftest.py holds the one definition of when OCCT is missing; this only gives it its type.
_TTC_REQUIRES_OCCT: pytest.MarkDecorator = _ttc_occt
_TTC_DOC: Final = "dA"
_TTC_PART_STUDIO: Final = "e2"
_TTC_ASSEMBLY: Final = "e1"
_TTC_OLD: Final = ("oldrevision", "oldfingerprint")
_TTC_WAIT_SECONDS: Final = 90.0
_TTC_LOGGER: Final = "solus.livebench.twin.capture"


@dataclass(frozen=True)
class _TtcWorld:
    source_id: uuid.UUID
    project_id: uuid.UUID
    team_id: uuid.UUID
    secrets: InMemorySecretStore
    cache: IntegrationCache
    registry: ConnectorRegistry


class _TtcPool:
    """An ARQ pool that records what it is asked to run."""

    def __init__(self) -> None:
        self.jobs: list[tuple[str, Any]] = []

    async def enqueue_job(self, name: str, *args: Any, **_kwargs: Any) -> None:
        self.jobs.append((name, *args))


@pytest.fixture
async def _ttc_onshape() -> AsyncIterator[tuple[FakeOnshape, Meter]]:
    fake = FakeOnshape(poll_depth=0)
    async with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=fake)
        yield fake, Meter(router)
    assert fake.unhandled == []


@pytest.fixture
def _ttc_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture(autouse=True)
async def _ttc_clean() -> AsyncIterator[None]:
    """Every test leaves no runner running and no dependencies bound."""
    yield
    await twin_meshes.close_process_runner()
    twin_capture.bind_twin_capture_deps(None)


@pytest.fixture
def _ttc_jobs(monkeypatch: pytest.MonkeyPatch) -> tuple[list[uuid.UUID], asyncio.Event]:
    """Every mesh job the in-process runner finishes, with an event set at the first."""
    done: list[uuid.UUID] = []
    finished = asyncio.Event()
    real = twin_meshes.prepare_mesh

    async def watched(deps: twin_meshes.MeshJobDeps, row_id: uuid.UUID | str) -> None:
        await real(deps, row_id)
        done.append(uuid.UUID(str(row_id)))
        finished.set()

    monkeypatch.setattr(twin_meshes, "prepare_mesh", watched)
    return done, finished


def _ttc_registry(cache: IntegrationCache) -> ConnectorRegistry:
    """The plain factory (what a mesh job reads the hook through) and the scoped one (what a sync
    builds), both over one integration cache."""

    def scoped(ctx: ConnectorContext) -> OnshapeConnector:
        return OnshapeConnector(
            client_id="cid", client_secret="sec", poll_interval=0.0, cache=cache,
            account_ref=ctx.account_ref,
        )  # fmt: skip

    registry = ConnectorRegistry()
    registry.register(
        "onshape", lambda: OnshapeConnector(client_id="cid", client_secret="sec", poll_interval=0)
    )
    registry.register_scoped("onshape", scoped)
    return registry


async def _ttc_world(maker: async_sessionmaker[AsyncSession], account: str) -> _TtcWorld:
    async with maker() as db:
        team = Team(name="T")
        db.add(team)
        await db.flush()
        project = Project(team_id=team.id, name="P")
        db.add(project)
        await db.flush()
        secret_ref = f"source/{uuid.uuid4()}/onshape"
        source = Source(
            project_id=project.id, team_id=team.id, type=SourceType.ONSHAPE, name="cad",
            status=SourceStatus.CONNECTED, config={"documents": [_TTC_DOC]},
            secret_ref=secret_ref, account_external_id=account,
        )  # fmt: skip
        db.add(source)
        await db.commit()
    secrets = InMemorySecretStore()
    await secrets.put(secret_ref, "tok")
    await secrets.put(refresh_secret_ref(secret_ref), "rt")
    cache = IntegrationCache(InMemoryCacheStore())
    registry = _ttc_registry(cache)
    return _TtcWorld(source.id, project.id, team.id, secrets, cache, registry)


async def _ttc_old_row(
    maker: async_sessionmaker[AsyncSession],
    world: _TtcWorld,
    element: str,
    document: str = _TTC_DOC,
) -> uuid.UUID:
    """A twin row of the element at an older revision: the twin already draws it."""
    async with maker() as db:
        row = CadTwinMesh(
            project_id=world.project_id, team_id=world.team_id, source_id=world.source_id,
            document_key=document, element_key=element, export_revision=_TTC_OLD[0],
            export_fingerprint=_TTC_OLD[1], keys=[], status="refused", reason="unreadable",
        )  # fmt: skip
        db.add(row)
        await db.commit()
        return row.id


async def _ttc_sync(
    maker: async_sessionmaker[AsyncSession], world: _TtcWorld, enqueue: Any = None
) -> uuid.UUID | None:
    return await worker.execute_source_sync(
        sessionmaker=maker,
        registry=world.registry,
        secret_store=world.secrets,
        source_id=world.source_id,
        store=InMemoryCacheStore(),
        enqueue_jobs=enqueue,
    )


def _ttc_deps(
    maker: async_sessionmaker[AsyncSession], world: _TtcWorld, tmp_path: Path
) -> twin_meshes.MeshJobDeps:
    store = LocalArtifactStore(str(tmp_path / "artifacts"))
    return twin_meshes.MeshJobDeps(maker, world.registry, world.cache, store)


async def _ttc_rows(maker: async_sessionmaker[AsyncSession], world: _TtcWorld) -> list[CadTwinMesh]:
    async with maker() as db:
        rows = await db.scalars(
            select(CadTwinMesh)
            .where(CadTwinMesh.source_id == world.source_id)
            .order_by(CadTwinMesh.created_at, CadTwinMesh.id)
        )
        return list(rows)


async def _ttc_element_revision(
    maker: async_sessionmaker[AsyncSession], world: _TtcWorld, element: str
) -> tuple[str, str]:
    """The export revision and fingerprint the sync wrote on the element's leaves."""
    async with maker() as db:
        nodes = await db.scalars(
            select(GraphEntity).where(
                GraphEntity.source_id == world.source_id,
                GraphEntity.deleted_at.is_(None),
                GraphEntity.attrs.contains({"element_id": element, "is_assembly": False}),
            )
        )
        pairs = {(n.attrs["export_revision"], n.attrs["export_fingerprint"]) for n in nodes}
    (pair,) = pairs
    return pair


async def _ttc_baseline(
    maker: async_sessionmaker[AsyncSession], meter: Meter, account: str
) -> tuple[int, int]:
    """Calls (attempts, oauth) of the same sync with no twin row: the capture's baseline."""
    world = await _ttc_world(maker, account)
    meter.reset()
    assert await _ttc_sync(maker, world) is not None
    return meter.attempts, meter.oauth


# ----------------------------------------------------------------------------- the capture


@_TTC_REQUIRES_OCCT
async def test_a_sync_queues_the_new_revision_of_a_drawn_element_and_the_job_readies_it(
    _ttc_onshape: tuple[FakeOnshape, Meter],
    _ttc_maker: async_sessionmaker[AsyncSession],
    _ttc_jobs: tuple[list[uuid.UUID], asyncio.Event],
    tmp_path: Path,
) -> None:
    _, meter = _ttc_onshape
    done, finished = _ttc_jobs
    baseline = await _ttc_baseline(_ttc_maker, meter, "acct-base")
    world = await _ttc_world(_ttc_maker, "acct-twin")
    old = await _ttc_old_row(_ttc_maker, world, _TTC_PART_STUDIO)
    twin_capture.bind_twin_capture_deps(_ttc_deps(_ttc_maker, world, tmp_path))

    meter.reset()
    assert await _ttc_sync(_ttc_maker, world) is not None
    await asyncio.wait_for(finished.wait(), _TTC_WAIT_SECONDS)

    rows = await _ttc_rows(_ttc_maker, world)
    assert [row.id for row in rows][0] == old
    (new,) = rows[1:]
    revision = await _ttc_element_revision(_ttc_maker, world, _TTC_PART_STUDIO)
    assert (new.export_revision, new.export_fingerprint) == revision != _TTC_OLD
    assert (new.document_key, new.element_key) == (_TTC_DOC, _TTC_PART_STUDIO)
    assert new.status == "ready" and new.artifact_id is not None and new.triangles
    assert new.requested_by is None  # the system asked, not a person
    assert done == [new.id]
    # The element of the same document that no twin draws is not captured.
    assert {row.element_key for row in rows} == {_TTC_PART_STUDIO}
    # Every host counted: the capture and the job added no call to the sync's own.
    assert (meter.attempts, meter.oauth) == baseline


@_TTC_REQUIRES_OCCT
async def test_an_element_with_no_twin_row_is_not_captured(
    _ttc_onshape: tuple[FakeOnshape, Meter],
    _ttc_maker: async_sessionmaker[AsyncSession],
    _ttc_jobs: tuple[list[uuid.UUID], asyncio.Event],
    tmp_path: Path,
) -> None:
    world = await _ttc_world(_ttc_maker, "acct-none")
    elsewhere = await _ttc_old_row(_ttc_maker, world, _TTC_PART_STUDIO, document="dZ")
    twin_capture.bind_twin_capture_deps(_ttc_deps(_ttc_maker, world, tmp_path))

    assert await _ttc_sync(_ttc_maker, world) is not None

    assert [row.id for row in await _ttc_rows(_ttc_maker, world)] == [elsewhere]
    assert _ttc_jobs[0] == []


@_TTC_REQUIRES_OCCT
async def test_a_sync_skipped_as_unchanged_captures_nothing_and_adds_no_call(
    _ttc_onshape: tuple[FakeOnshape, Meter],
    _ttc_maker: async_sessionmaker[AsyncSession],
    _ttc_jobs: tuple[list[uuid.UUID], asyncio.Event],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _, meter = _ttc_onshape
    base = await _ttc_world(_ttc_maker, "acct-base")
    assert await _ttc_sync(_ttc_maker, base) is not None
    meter.reset()
    await _ttc_sync(_ttc_maker, base)
    baseline = (meter.attempts, meter.oauth)

    world = await _ttc_world(_ttc_maker, "acct-twin")
    await _ttc_old_row(_ttc_maker, world, _TTC_PART_STUDIO)
    twin_capture.bind_twin_capture_deps(_ttc_deps(_ttc_maker, world, tmp_path))
    assert await _ttc_sync(_ttc_maker, world) is not None
    await asyncio.wait_for(_ttc_jobs[1].wait(), _TTC_WAIT_SECONDS)
    before = [(row.id, row.status) for row in await _ttc_rows(_ttc_maker, world)]
    seen: list[tuple[str, str]] = []
    real = twin_capture.TwinCapture.observe

    def spied(self: twin_capture.TwinCapture, document: str, element: str, *rest: str) -> None:
        seen.append((document, element))
        real(self, document, element, *rest)

    monkeypatch.setattr(twin_capture.TwinCapture, "observe", spied)
    meter.reset()
    await _ttc_sync(_ttc_maker, world)

    assert seen == []
    assert [(row.id, row.status) for row in await _ttc_rows(_ttc_maker, world)] == before
    assert len(_ttc_jobs[0]) == 1
    assert (meter.attempts, meter.oauth) == baseline


@_TTC_REQUIRES_OCCT
async def test_in_the_worker_the_capture_enqueues_one_mesh_job_per_row(
    _ttc_onshape: tuple[FakeOnshape, Meter],
    _ttc_maker: async_sessionmaker[AsyncSession],
    _ttc_jobs: tuple[list[uuid.UUID], asyncio.Event],
    tmp_path: Path,
) -> None:
    _, meter = _ttc_onshape
    world = await _ttc_world(_ttc_maker, "acct-arq")
    await _ttc_old_row(_ttc_maker, world, _TTC_PART_STUDIO)
    pool = _TtcPool()

    assert await _ttc_sync(_ttc_maker, world, enqueue=pool_enqueue(pool)) is not None

    (_, new) = await _ttc_rows(_ttc_maker, world)
    assert new.status == "queued"
    assert pool.jobs == [(twin_meshes.MESH_JOB_NAME, str(new.id))]
    assert _ttc_jobs[0] == []  # the API's runner is not used where a pool is
    deps = _ttc_deps(_ttc_maker, world, tmp_path)
    ctx = {
        "sessionmaker": deps.sessionmaker,
        "registry": deps.registry,
        "integration_cache": deps.cache,
        "artifact_store": deps.artifact_store,
    }
    meter.reset()
    await worker.twin_mesh_prepare(ctx, pool.jobs[0][1])
    (_, ready) = await _ttc_rows(_ttc_maker, world)
    assert ready.status == "ready" and ready.artifact_id is not None
    assert (meter.attempts, meter.oauth) == (0, 0)


@_TTC_REQUIRES_OCCT
async def test_with_no_runner_dependencies_the_row_waits_queued_and_the_sync_succeeds(
    _ttc_onshape: tuple[FakeOnshape, Meter],
    _ttc_maker: async_sessionmaker[AsyncSession],
    _ttc_jobs: tuple[list[uuid.UUID], asyncio.Event],
    caplog: pytest.LogCaptureFixture,
) -> None:
    world = await _ttc_world(_ttc_maker, "acct-unbound")
    await _ttc_old_row(_ttc_maker, world, _TTC_PART_STUDIO)

    with caplog.at_level(logging.WARNING, logger=_TTC_LOGGER):
        assert await _ttc_sync(_ttc_maker, world) is not None

    (_, new) = await _ttc_rows(_ttc_maker, world)
    assert new.status == "queued"
    assert _ttc_jobs[0] == []
    assert [r.getMessage() for r in caplog.records] == [
        f"twin capture source={world.source_id}: 1 mesh row(s) not dispatched (no runner)"
    ]


@_TTC_REQUIRES_OCCT
async def test_a_capture_that_fails_never_fails_the_sync(
    _ttc_onshape: tuple[FakeOnshape, Meter],
    _ttc_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    world = await _ttc_world(_ttc_maker, "acct-broken")
    old = await _ttc_old_row(_ttc_maker, world, _TTC_PART_STUDIO)

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("PRIVATE-DETAIL")

    monkeypatch.setattr(twin_meshes, "queue_element_meshes", broken)
    with caplog.at_level(logging.ERROR, logger=_TTC_LOGGER):
        sync_id = await _ttc_sync(_ttc_maker, world)

    assert sync_id is not None
    assert [row.id for row in await _ttc_rows(_ttc_maker, world)] == [old]
    (record,) = caplog.records
    assert record.getMessage() == (
        f"twin capture source={world.source_id} failed after sync {sync_id}: RuntimeError"
    )


@_TTC_REQUIRES_OCCT
async def test_the_scene_capture_still_captures_beside_the_twin_capture(
    _ttc_onshape: tuple[FakeOnshape, Meter],
    _ttc_maker: async_sessionmaker[AsyncSession],
    _ttc_jobs: tuple[list[uuid.UUID], asyncio.Event],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    world = await _ttc_world(_ttc_maker, "acct-scene")
    await _ttc_old_row(_ttc_maker, world, _TTC_PART_STUDIO)
    twin_capture.bind_twin_capture_deps(_ttc_deps(_ttc_maker, world, tmp_path))
    model = cad_refresh.ModelCapture(uuid.uuid4(), 1, [], uuid.uuid4())
    plan = cad_refresh.RefreshPlan(
        world.source_id,
        world.project_id,
        cad_refresh.ExportCapture({(_TTC_DOC, _TTC_PART_STUDIO)}),
        [model],
    )
    completed: list[cad_refresh.RefreshPlan] = []

    async def prepared(_session: AsyncSession, _source_id: uuid.UUID) -> cad_refresh.RefreshPlan:
        return plan

    async def complete(
        _maker: Any, _store: Any, done: cad_refresh.RefreshPlan, *_a: Any, **_k: Any
    ) -> None:
        completed.append(done)

    monkeypatch.setattr(cad_refresh, "prepare", prepared)
    monkeypatch.setattr(cad_refresh, "complete", complete)
    assert await _ttc_sync(_ttc_maker, world) is not None
    await asyncio.wait_for(_ttc_jobs[1].wait(), _TTC_WAIT_SECONDS)

    assert completed == [plan]
    ((key, (_, content)),) = plan.capture.exports.items()
    assert key == (_TTC_DOC, _TTC_PART_STUDIO) and content.startswith("ISO-10303-21")
    (_, new) = await _ttc_rows(_ttc_maker, world)
    assert new.status == "ready"


# ----------------------------------------------------------------------------- no database


def test_the_capture_holds_ids_only_never_the_step_text() -> None:
    capture = twin_capture.TwinCapture(
        source_id=uuid.UUID(int=1),
        project_id=uuid.UUID(int=2),
        team_id=uuid.UUID(int=3),
        known=frozenset({("d1", "e1")}),
    )
    secret = "ISO-10303-21; PRIVATE-GEOMETRY-MARK"

    capture.observe("d1", "e1", "rev", secret)
    capture.observe("d1", "e9", "rev", secret)  # no twin draws it

    assert capture.captured == {("d1", "e1")}
    assert "PRIVATE-GEOMETRY-MARK" not in repr(vars(capture))


def test_the_chained_observer_calls_the_scene_observer_then_the_twin_one() -> None:
    capture = twin_capture.TwinCapture(
        source_id=uuid.UUID(int=1),
        project_id=uuid.UUID(int=2),
        team_id=uuid.UUID(int=3),
        known=frozenset({("d1", "e1")}),
    )
    scene: list[tuple[str, ...]] = []

    capture.chained(lambda *args: scene.append(args))("d1", "e1", "rev", "STEP")
    capture.chained(None)("d1", "e1", "rev", "STEP")

    assert scene == [("d1", "e1", "rev", "STEP")]
    assert capture.captured == {("d1", "e1")}


async def test_a_connector_without_the_observer_runs_with_no_capture(
    _ttc_maker: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[Any] = []

    async def run(connector: Any, *_args: Any, **_kwargs: Any) -> None:
        ran.append(connector)

    async def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("no capture for a connector with no export observer")

    monkeypatch.setattr(worker, "_run", run)
    monkeypatch.setattr(twin_capture, "open_twin_capture", refused)
    monkeypatch.setattr(cad_refresh, "prepare", refused)
    connector = object()

    result = await worker._run_with_scene(
        connector, uuid.uuid4(), _ttc_maker, InMemorySecretStore(), SyncTrigger.MANUAL,
        None, None, False, None, None,
    )  # fmt: skip

    assert result is None and ran == [connector]


def test_the_worker_names_no_connector_class_in_run_with_scene() -> None:
    source = inspect.getsource(worker._run_with_scene)

    assert "OnshapeConnector" not in source
    assert "isinstance(connector" not in source
    assert 'hasattr(connector, "scene_export_observer")' in source


def test_the_shared_module_names_no_vendor() -> None:
    text = Path(inspect.getfile(twin_capture)).read_text().lower()

    assert "onshape" not in text


# ------------------------------- SOLUSDEV-330 P8-30b (A22 e): an applied review's unit


async def _ttc_leaf(
    maker: async_sessionmaker[AsyncSession], world: _TtcWorld, document: str, live: bool = True
) -> None:
    """A leaf of the element `(document, e2)`; deleted when not `live`."""
    async with maker() as db:
        db.add(
            GraphEntity(
                project_id=world.project_id, source_id=world.source_id, kind="part",
                domain="mechanical", origin="connector", name="leaf",
                external_ref=f"{document}:{_TTC_PART_STUDIO}:k1",
                attrs={"document_id": document, "element_id": _TTC_PART_STUDIO,
                       "is_assembly": False},
                deleted_at=None if live else utcnow(),
            )
        )  # fmt: skip
        await db.commit()


async def test_a_units_capture_holds_the_drawn_elements_under_its_prefix_only(
    _ttc_maker: async_sessionmaker[AsyncSession],
) -> None:
    world = await _ttc_world(_ttc_maker, "acct-unit")
    for document, live in ((_TTC_DOC, True), ("dZ", True), ("dY", False)):
        await _ttc_old_row(_ttc_maker, world, _TTC_PART_STUDIO, document=document)
        await _ttc_leaf(_ttc_maker, world, document, live)
    await _ttc_old_row(_ttc_maker, world, _TTC_ASSEMBLY)  # drawn, but no live leaf

    unit = await twin_capture.unit_twin_capture(_ttc_maker, world.source_id, f"{_TTC_DOC}:")
    whole = await twin_capture.unit_twin_capture(_ttc_maker, world.source_id, None)

    assert len(unit.known) == 4
    assert unit.captured == {(_TTC_DOC, _TTC_PART_STUDIO)}
    assert whole.captured == {(_TTC_DOC, _TTC_PART_STUDIO), ("dZ", _TTC_PART_STUDIO)}
