"""SOLUSDEV-330 P8-30b: after an applied review, the twin and the scenes follow as after a sync
of that unit (spec A22 e and f; docs/api/workspace.md "Sync per node").

`finish_staged_apply` makes no connector call: it reads what the review's fetch stored through
the plain connector's `stored_export` hook. The connector here is a double holding only the two
hooks a finish reads; every host is counted at a respx router behind the Meter (zero calls).
Tessellation is a double; mesh and model jobs are counted at a fake pool.
"""

from __future__ import annotations

import copy
import logging
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, cast
from unittest.mock import AsyncMock

import pytest
import respx
from conftest import create_project, create_team, me
from fixtures.onshape_fake import FakeOnshape, Meter
from httpx import AsyncClient
from solus_api.connectors import step_parser, worker
from solus_api.connectors.registry import ConnectorRegistry
from solus_api.livebench.scene import cad_refresh
from solus_api.livebench.scene.service import SceneService
from solus_api.livebench.twin import twin_meshes
from solus_api.models import (
    CadTwinMesh,
    Domain,
    GraphEntity,
    JobStatus,
    Project,
    Source,
    SourceStatus,
    SourceType,
    Sync,
    SyncTrigger,
    Team,
    utcnow,
)
from solus_api.routers import sources
from solus_api.services.node_sync import staged_finish
from solus_api.storage.artifact_store import LocalArtifactStore
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

_TSF_E: Final = ("dA", "e1")  # the element of the applied unit
_TSF_F: Final = ("dB", "e7")  # an element of another unit, also drawn by the twin
_TSF_STEP: Final = "ISO-10303-21; stored by the review's fetch"
_TSF_URDF: Final = (
    b'<robot name="r"><link name="base"><visual><geometry>'
    b'<mesh filename="a.stl"/></geometry></visual></link></robot>'
)
_TSF_STL: Final = (
    b"solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\n"
    b"vertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid t"
)


class _TsfCad:
    """The plain connector's two hooks a finish reads, over the exports a fetch stored."""

    def __init__(self) -> None:
        self.stored: dict[tuple[str, str, str], str] = {}

    def unit_key_prefix(self, unit_key: str) -> str:
        return f"{unit_key}:"

    async def stored_export(
        self, cache: Any, account_ref: str, attrs: Mapping[str, Any]
    ) -> str | None:
        key = (attrs.get("document_id"), attrs.get("element_id"), attrs.get("export_revision"))
        return self.stored.get(cast(tuple[str, str, str], key))


@dataclass
class _TsfPool:
    """Every job the finish asked a queue to run: (name, project, row or request)."""

    jobs: list[tuple[Any, ...]] = field(default_factory=list)

    async def enqueue(self, name: str, *args: Any) -> None:
        self.jobs.append((name, *args))


@dataclass(frozen=True)
class _TsfWorld:
    project: uuid.UUID
    team: uuid.UUID
    source: uuid.UUID
    leaf: uuid.UUID  # E's leaf, `dA:e1:p1`
    sync: uuid.UUID  # the applied review's Sync


@pytest.fixture
def _tsf_maker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture(autouse=True)
def _tsf_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    """A STEP reader is present (a mesh is askable); nothing is tessellated here."""
    monkeypatch.setattr(step_parser, "step_reader_available", lambda: True)


@pytest.fixture
async def _tsf_meter() -> AsyncIterator[Meter]:
    async with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=FakeOnshape(poll_depth=0))
        meter = Meter(router)
        yield meter
    assert (meter.attempts, meter.counted) == (0, 0), "a finish made a call"


@pytest.fixture
def _tsf_cad() -> _TsfCad:
    return _TsfCad()


@pytest.fixture
def _tsf_deps(
    _tsf_maker: async_sessionmaker[AsyncSession], _tsf_cad: _TsfCad, tmp_path: Path
) -> twin_meshes.MeshJobDeps:
    registry = ConnectorRegistry()
    registry.register("onshape", lambda: cast(Any, _tsf_cad))
    store = LocalArtifactStore(str(tmp_path / "artifacts"))
    return twin_meshes.MeshJobDeps(_tsf_maker, registry, None, store)


def _tsf_leaf(world: tuple[uuid.UUID, uuid.UUID], source: Source, el: tuple[str, str]) -> Any:
    attrs = {"document_id": el[0], "element_id": el[1], "is_assembly": False}
    revision = {"observed_microversion": "r1", "export_revision": "r1"}
    return GraphEntity(
        project_id=world[0], source_id=source.id, kind="part", domain=Domain.MECHANICAL,
        origin="connector", name=f"leaf {el[1]}", external_ref=f"{el[0]}:{el[1]}:p1",
        attrs={**attrs, **revision, "export_fingerprint": "fp"},
    )  # fmt: skip


def _tsf_mesh(world: _TsfWorld, el: tuple[str, str], revision: str, status: str) -> CadTwinMesh:
    return CadTwinMesh(
        project_id=world.project, team_id=world.team, source_id=world.source,
        document_key=el[0], element_key=el[1], export_revision=revision,
        export_fingerprint="fp", keys=[], status=status,
        reason=None if status == "ready" else "unreadable",
    )  # fmt: skip


async def _tsf_team(maker: async_sessionmaker[AsyncSession]) -> tuple[uuid.UUID, uuid.UUID]:
    async with maker() as db:
        team = Team(name="T")
        db.add(team)
        await db.flush()
        project = Project(team_id=team.id, name="P")
        db.add(project)
        await db.commit()
        return project.id, team.id


async def _tsf_world(
    maker: async_sessionmaker[AsyncSession], project: uuid.UUID, team: uuid.UUID,
    status: JobStatus = JobStatus.SUCCEEDED, unit: str = "dA",
) -> _TsfWorld:  # fmt: skip
    """A CAD source tracking dA and dB, a leaf of E and of F at r1, the twin drawing both at
    r1, and the Sync an Apply of `unit` recorded (`status`)."""
    async with maker() as db:
        source = Source(
            project_id=project, team_id=team, type=SourceType.ONSHAPE, name="cad",
            status=SourceStatus.CONNECTED, config={"documents": ["dA", "dB"]},
            secret_ref=f"source/{uuid.uuid4()}/cad", account_external_id="acct",
        )  # fmt: skip
        db.add(source)
        await db.flush()
        leaf = _tsf_leaf((project, team), source, _TSF_E)
        db.add_all([leaf, _tsf_leaf((project, team), source, _TSF_F)])
        sync = Sync(
            source_id=source.id, project_id=project, trigger=SyncTrigger.MANUAL, status=status,
            started_at=utcnow(), finished_at=utcnow(), unit_key=unit,
        )  # fmt: skip
        db.add(sync)
        await db.commit()
        world = _TsfWorld(project, team, source.id, leaf.id, sync.id)
        db.add_all([_tsf_mesh(world, el, "r1", "ready") for el in (_TSF_E, _TSF_F)])
        await db.commit()
        return world


async def _tsf_move(maker: async_sessionmaker[AsyncSession], world: _TsfWorld) -> None:
    """What the applied review wrote: every leaf at r2 (F's unit was not applied, but its leaf
    moved too: only the unit's elements may be queued)."""
    async with maker() as db:
        for leaf in await db.scalars(
            select(GraphEntity).where(GraphEntity.source_id == world.source)
        ):
            moved = {"observed_microversion": "r2", "export_revision": "r2"}
            leaf.attrs = {**leaf.attrs, **moved}
        await db.commit()


async def _tsf_meshes(
    maker: async_sessionmaker[AsyncSession], world: _TsfWorld
) -> dict[tuple[str, str, str], CadTwinMesh]:
    async with maker() as db:
        rows = await db.scalars(select(CadTwinMesh).where(CadTwinMesh.source_id == world.source))
        return {(r.document_key, r.element_key, r.export_revision): r for r in rows}


async def _tsf_finish(
    deps: twin_meshes.MeshJobDeps, world: _TsfWorld, pool: _TsfPool, unit: str | None = "dA"
) -> None:
    await staged_finish.finish_staged_apply(
        deps, world.source, unit, world.sync, enqueue=pool.enqueue
    )


# ------------------------------------------------------------------------------- the twin


async def test_the_twin_queues_the_units_drawn_element_at_its_new_revision_only(
    _tsf_maker: async_sessionmaker[AsyncSession],
    _tsf_deps: twin_meshes.MeshJobDeps,
    _tsf_cad: _TsfCad,
    _tsf_meter: Meter,
) -> None:
    world = await _tsf_world(_tsf_maker, *await _tsf_team(_tsf_maker))
    await _tsf_move(_tsf_maker, world)
    _tsf_cad.stored[(*_TSF_E, "r2")] = _TSF_STEP
    pool = _TsfPool()

    await _tsf_finish(_tsf_deps, world, pool)

    rows = await _tsf_meshes(_tsf_maker, world)
    assert set(rows) == {(*_TSF_E, "r1"), (*_TSF_E, "r2"), (*_TSF_F, "r1")}
    queued = rows[(*_TSF_E, "r2")]
    assert (queued.status, queued.requested_by) == ("queued", None)  # the system asked
    assert pool.jobs == [(twin_meshes.MESH_JOB_NAME, str(world.project), str(queued.id))]


async def test_an_element_with_a_mesh_at_its_current_revision_is_not_queued_again(
    _tsf_maker: async_sessionmaker[AsyncSession],
    _tsf_deps: twin_meshes.MeshJobDeps,
    _tsf_meter: Meter,
) -> None:
    world = await _tsf_world(_tsf_maker, *await _tsf_team(_tsf_maker))
    await _tsf_move(_tsf_maker, world)
    async with _tsf_maker() as db:
        db.add(_tsf_mesh(world, _TSF_E, "r2", "ready"))
        await db.commit()
    before = {key: row.id for key, row in (await _tsf_meshes(_tsf_maker, world)).items()}
    pool = _TsfPool()

    await _tsf_finish(_tsf_deps, world, pool)

    after = {key: row.id for key, row in (await _tsf_meshes(_tsf_maker, world)).items()}
    assert (after, pool.jobs) == (before, [])


async def test_a_mesh_whose_export_is_no_longer_stored_ends_refused(
    _tsf_maker: async_sessionmaker[AsyncSession],
    _tsf_deps: twin_meshes.MeshJobDeps,
    _tsf_meter: Meter,
) -> None:
    world = await _tsf_world(_tsf_maker, *await _tsf_team(_tsf_maker))
    await _tsf_move(_tsf_maker, world)  # the cache entry is gone: nothing stored at r2
    pool = _TsfPool()

    await _tsf_finish(_tsf_deps, world, pool)
    (_, _, row_id), *_ = pool.jobs
    await twin_meshes.prepare_mesh(_tsf_deps, row_id)

    row = (await _tsf_meshes(_tsf_maker, world))[(*_TSF_E, "r2")]
    assert (row.status, row.reason) == ("refused", "no_stored_geometry")


# ----------------------------------------------------------------------------- the scenes


async def _tsf_scene(
    client: AsyncClient,
    headers: dict[str, str],
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_TsfWorld, uuid.UUID, uuid.UUID]:
    """A scene of Alice's bound to E and refreshed at r1: (world, scene id, Alice's id)."""
    user = uuid.UUID((await me(client, headers))["id"])
    team = await create_team(client, headers)
    project = await create_project(client, headers, team["id"])
    world = await _tsf_world(maker, uuid.UUID(project["id"]), uuid.UUID(team["id"]))
    monkeypatch.setattr(sources, "enqueue_sync", AsyncMock(side_effect=_tsf_queued))
    return world, await _tsf_bound(client, headers, maker, world, world.leaf), user


async def _tsf_bound(
    client: AsyncClient, headers: dict[str, str], maker: async_sessionmaker[AsyncSession],
    world: _TsfWorld, leaf: uuid.UUID,
) -> uuid.UUID:  # fmt: skip
    """A scene of a new robot bound to `leaf` and refreshed at r1: its id."""
    robot = GraphEntity(
        project_id=world.project, kind="physical_robot", domain=Domain.RUNTIME, origin="manual",
        name="Robot",
    )  # fmt: skip
    async with maker() as db:
        db.add(robot)
        await db.commit()
    base = f"/api/v1/projects/{world.project}"
    model = await _tsf_model(client, headers, base, robot.id)
    bound = await client.put(
        f"{base}/bench/scene/models/{model['id']}/cad-bindings", headers=headers,
        json={"expected_version": model["version"], "bindings": [
            {"mesh_key": next(iter(model["model"]["meshes"])), "source_entity_id": str(leaf)}
        ]},
    )  # fmt: skip
    assert bound.status_code == 202, bound.text
    scene = uuid.UUID(model["id"])
    await _tsf_refreshed(maker, scene)
    return scene


async def _tsf_queued(session: AsyncSession, *_args: Any, **_kwargs: Any) -> uuid.UUID:
    """The binding's sync, not run: its caller's work is committed as `enqueue_sync` commits."""
    await session.commit()
    return uuid.uuid4()


async def _tsf_model(
    client: AsyncClient, headers: dict[str, str], base: str, robot: uuid.UUID
) -> dict[str, Any]:
    ids = []
    for name, content in (("model.xml", _TSF_URDF), ("a.stl", _TSF_STL)):
        files = {"file": (name, content, "application/xml")}
        sent = await client.post(
            f"{base}/artifacts", headers=headers, files=files,
            data={"media_type": "application/xml"},
        )  # fmt: skip
        assert sent.status_code == 201, sent.text
        ids.append(sent.json()["data"]["artifact_id"])
    made = await client.post(
        f"{base}/bench/scene/models", headers=headers,
        json={"robot_id": str(robot), "artifact_id": ids[0], "name": "model", "format": "urdf",
              "meshes": [{"reference": "a.stl", "artifact_id": ids[1]}]},
    )  # fmt: skip
    assert made.status_code == 201, made.text
    data: dict[str, Any] = made.json()["data"]
    return data


async def _tsf_refreshed(maker: async_sessionmaker[AsyncSession], scene: uuid.UUID) -> None:
    """The scene as a refresh at r1 left it: its binding observed r1, its status current."""
    async with maker() as db:
        row = await db.get(GraphEntity, scene)
        assert row is not None
        attrs = copy.deepcopy(row.attrs)
        attrs["cad_bindings"][0]["observed_microversion"] = "r1"
        row.attrs, row.version = {**attrs, "refresh_status": "current"}, row.version + 1
        await db.commit()


async def _tsf_scene_row(maker: async_sessionmaker[AsyncSession], scene: uuid.UUID) -> GraphEntity:
    async with maker() as db:
        row = await db.get(GraphEntity, scene)
        assert row is not None
        return row


def _tsf_tessellate(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    async def tessellate(content: str, keys: list[str]) -> dict[str, Any]:
        seen.append(content)
        return {key: {"vertices": [0, 0, 0, 1, 0, 0, 0, 1, 0]} for key in keys}

    monkeypatch.setattr(cad_refresh, "tessellate_isolated", tessellate)
    return seen


def _tsf_regenerated(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """Every scene whose models' regeneration a completed plan queued."""
    seen: list[uuid.UUID] = []

    async def regenerate(_maker: Any, plan: cad_refresh.RefreshPlan, _enqueue: Any) -> None:
        seen.extend(model.identity for model in plan.models)

    monkeypatch.setattr(cad_refresh, "regenerate_models", regenerate)
    return seen


async def test_a_scene_bound_to_the_element_follows_the_applied_revision(
    client: AsyncClient,
    alice_headers: dict[str, str],
    _tsf_maker: async_sessionmaker[AsyncSession],
    _tsf_deps: twin_meshes.MeshJobDeps,
    _tsf_cad: _TsfCad,
    _tsf_meter: Meter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, scene, _ = await _tsf_scene(client, alice_headers, _tsf_maker, monkeypatch)
    await _tsf_move(_tsf_maker, world)
    _tsf_cad.stored[(*_TSF_E, "r2")] = _TSF_STEP
    tessellated, regenerated = _tsf_tessellate(monkeypatch), _tsf_regenerated(monkeypatch)

    await _tsf_finish(_tsf_deps, world, _TsfPool())

    attrs = (await _tsf_scene_row(_tsf_maker, scene)).attrs
    assert attrs["cad_bindings"][0]["observed_microversion"] == "r2"
    assert (attrs["refresh_status"], attrs.get("refresh_error")) == ("current", None)
    assert (tessellated, regenerated) == ([_TSF_STEP], [scene])


async def test_a_scene_whose_export_is_gone_is_left_stale_and_untouched(
    client: AsyncClient,
    alice_headers: dict[str, str],
    _tsf_maker: async_sessionmaker[AsyncSession],
    _tsf_deps: twin_meshes.MeshJobDeps,
    _tsf_meter: Meter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world, scene, user = await _tsf_scene(client, alice_headers, _tsf_maker, monkeypatch)
    await _tsf_move(_tsf_maker, world)  # nothing stored at r2
    completed = AsyncMock()
    monkeypatch.setattr(cad_refresh, "complete", completed)
    before = await _tsf_scene_row(_tsf_maker, scene)

    await _tsf_finish(_tsf_deps, world, _TsfPool())

    after = await _tsf_scene_row(_tsf_maker, scene)
    completed.assert_not_awaited()
    assert (after.version, after.attrs) == (before.version, before.attrs)
    assert after.attrs.get("refresh_error") is None
    async with _tsf_maker() as db:
        status = await cad_refresh.output_status(SceneService(db, world.project, user), after.attrs)
    assert status == "stale"


async def test_only_the_scene_whose_export_is_gone_stays_stale_the_others_follow(
    client: AsyncClient,
    alice_headers: dict[str, str],
    _tsf_maker: async_sessionmaker[AsyncSession],
    _tsf_deps: twin_meshes.MeshJobDeps,
    _tsf_cad: _TsfCad,
    _tsf_meter: Meter,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two scenes of the applied unit: X bound to E (its export is no longer stored), Y bound to
    another element of dA (stored). Y follows the applied revision; X alone reads stale (A23 b)."""
    world, x, user = await _tsf_scene(client, alice_headers, _tsf_maker, monkeypatch)
    async with _tsf_maker() as db:
        source = await db.get(Source, world.source)
        assert source is not None
        other = _tsf_leaf((world.project, world.team), source, ("dA", "e2"))
        db.add(other)
        await db.commit()
    y = await _tsf_bound(client, alice_headers, _tsf_maker, world, other.id)
    await _tsf_move(_tsf_maker, world)
    _tsf_cad.stored[("dA", "e2", "r2")] = _TSF_STEP  # E's export at r2 is gone
    tessellated, regenerated = _tsf_tessellate(monkeypatch), _tsf_regenerated(monkeypatch)
    before = await _tsf_scene_row(_tsf_maker, x)

    await _tsf_finish(_tsf_deps, world, _TsfPool())

    followed = (await _tsf_scene_row(_tsf_maker, y)).attrs
    assert followed["cad_bindings"][0]["observed_microversion"] == "r2"
    assert (followed["refresh_status"], followed.get("refresh_error")) == ("current", None)
    assert (tessellated, regenerated) == ([_TSF_STEP], [y])
    stale = await _tsf_scene_row(_tsf_maker, x)
    assert (stale.version, stale.attrs) == (before.version, before.attrs)
    async with _tsf_maker() as db:
        status = await cad_refresh.output_status(SceneService(db, world.project, user), stale.attrs)
    assert status == "stale"


async def test_the_plan_splits_into_one_part_per_scene_and_one_for_the_imports(
    _tsf_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Each part needs only its own targets: a scene its live leaves (a binding naming nothing
    adds none), the pending imports their roots."""
    world = await _tsf_world(_tsf_maker, *await _tsf_team(_tsf_maker))
    async with _tsf_maker() as db:
        f_leaf = await db.scalar(select(GraphEntity.id).where(GraphEntity.name == "leaf e7"))
        pending = GraphEntity(
            project_id=world.project, kind="cad_import", domain=Domain.MECHANICAL,
            origin="manual", name="import", attrs={"source_entity_id": str(f_leaf)},
        )  # fmt: skip
        db.add(pending)
        await db.commit()
    scene = cad_refresh.ModelCapture(
        uuid.uuid4(), 1, [{"source_entity_id": str(world.leaf)}, {"source_entity_id": "x"}],
        uuid.uuid4(),
    )  # fmt: skip
    plan = cad_refresh.RefreshPlan(
        world.source, world.project, cad_refresh.ExportCapture({_TSF_E, _TSF_F}), [scene],
        imports=[pending.id],
    )  # fmt: skip

    async with _tsf_maker() as db:
        parts = await staged_finish._sf_parts(db, plan)

    assert [(p.capture.targets, p.models, p.imports) for p in parts] == [
        ({_TSF_E}, [scene], []),
        ({_TSF_F}, [], [pending.id]),
    ]


# ------------------------------------------------------------- what the finish never does


@pytest.mark.parametrize(
    ("status", "unit"), [(JobStatus.FAILED, "dA"), (JobStatus.SUCCEEDED, "dB")],
    ids=["failed", "another_unit"],
)  # fmt: skip
async def test_the_finish_of_a_failed_sync_or_of_another_unit_does_nothing(
    _tsf_maker: async_sessionmaker[AsyncSession],
    _tsf_deps: twin_meshes.MeshJobDeps,
    _tsf_cad: _TsfCad,
    _tsf_meter: Meter,
    monkeypatch: pytest.MonkeyPatch,
    status: JobStatus,
    unit: str,
) -> None:
    world = await _tsf_world(_tsf_maker, *await _tsf_team(_tsf_maker), status=status, unit=unit)
    await _tsf_move(_tsf_maker, world)
    _tsf_cad.stored[(*_TSF_E, "r2")] = _TSF_STEP
    prepared = AsyncMock()
    monkeypatch.setattr(cad_refresh, "prepare", prepared)
    pool = _TsfPool()

    await _tsf_finish(_tsf_deps, world, pool)

    assert (await _tsf_meshes(_tsf_maker, world)).keys() == {(*_TSF_E, "r1"), (*_TSF_F, "r1")}
    assert pool.jobs == []
    prepared.assert_not_awaited()


async def test_a_finish_that_fails_never_raises_and_logs_ids_only(
    _tsf_maker: async_sessionmaker[AsyncSession],
    _tsf_deps: twin_meshes.MeshJobDeps,
    _tsf_cad: _TsfCad,
    _tsf_meter: Meter,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    world = await _tsf_world(_tsf_maker, *await _tsf_team(_tsf_maker))
    await _tsf_move(_tsf_maker, world)
    _tsf_cad.stored[(*_TSF_E, "r2")] = _TSF_STEP
    monkeypatch.setattr(cad_refresh, "prepare", AsyncMock(side_effect=RuntimeError("leaf text")))
    pool = _TsfPool()

    with caplog.at_level(logging.WARNING, logger=staged_finish.logger.name):
        await _tsf_finish(_tsf_deps, world, pool)

    (record,) = [r for r in caplog.records if r.name == staged_finish.logger.name]
    message = record.getMessage()
    assert f"source={world.source}" in message and f"sync={world.sync}" in message
    assert "RuntimeError" in message and "leaf text" not in message
    assert len(pool.jobs) == 1  # the twin still followed: each part is guarded alone


async def test_the_workers_job_calls_the_finish_with_the_workers_own_objects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[Any, ...]] = []

    async def finish(deps: Any, *ids: Any, **kwargs: Any) -> None:
        seen.append((deps, ids, kwargs))

    monkeypatch.setattr(staged_finish, "finish_staged_apply", finish)
    ctx: dict[str, Any] = {
        "sessionmaker": object(), "registry": object(), "integration_cache": object(),
        "artifact_store": object(), "graph_hub": object(), "redis": object(),
    }  # fmt: skip
    source, sync = uuid.uuid4(), uuid.uuid4()

    await worker.finish_staged_apply_job(ctx, str(source), "dA", str(sync))
    await worker.finish_staged_apply_job(ctx, str(source), "", str(sync))

    (deps, ids, kwargs), (_, whole, _) = seen
    assert (deps.sessionmaker, deps.registry, deps.cache, deps.artifact_store) == (
        ctx["sessionmaker"], ctx["registry"], ctx["integration_cache"], ctx["artifact_store"],
    )  # fmt: skip
    assert (ids, whole) == ((source, "dA", sync), (source, None, sync))
    assert kwargs["hub"] is ctx["graph_hub"] and kwargs["enqueue"] is not None


def test_the_shared_module_names_no_provider() -> None:
    import inspect

    text = Path(inspect.getfile(staged_finish)).read_text().lower()
    assert not any(name in text for name in ("onshape", "kicad", "github"))
