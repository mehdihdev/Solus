"""SOLUSDEV-330 P8-29: a metered source's calls are spent only by the owner of its account
connection (ADR-044 item 6 as amended; spec 1.20 "Where it is checked").

Every human-started spend goes through `routers/sources.enqueue_sync`. For a CAD source bound to
member A's connection, member B is refused 403 `not_connection_owner` on each of the five
routes and on SOL's scene import, with 0 calls and nothing recorded (no job, the document list
unchanged, no pending import); A passes each; a legacy grant is refused for everyone; a revoked
source is 409 `not_connected`; the two reconciles after an approved write still enqueue.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Final
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from conftest import BOB, add_member, create_project, create_team, me
from fastapi import BackgroundTasks, FastAPI
from httpx import AsyncClient
from solus_api.agent.onshape_turn_sync import create_turn_sync
from solus_api.agent.tools.bench_scene import build_bench_scene_tools
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode
from solus_api.deps import ProjectContext
from solus_api.livebench.scene.cad_import import IMPORT_KIND
from solus_api.models import (
    AccountConnection,
    ConnectionStatus,
    Domain,
    GraphEntity,
    Job,
    Membership,
    Project,
    Source,
    SourceStatus,
    SourceType,
    Team,
    User,
)
from solus_api.routers import sources
from solus_api.routers.sol import create_scene_enqueue
from solus_api.routers.sol_confirmations import sync_enqueuer
from solus_api.services.node_sync import node_sync_service
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_scene_parser import STL

_TNSSP_IDENTITY: Final = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
_TNSSP_URDF: Final = (
    b'<robot name="r"><link name="base"><visual><geometry>'
    b'<mesh filename="a.stl"/></geometry></visual></link></robot>'
)
_TNSSP_OTHERS: Final = "This source uses another person's account. Ask them to sync it."
_TNSSP_OLDER: Final = (
    "This source uses an older connection. Reconnect it from your account to sync it."
)


@dataclass(frozen=True)
class _TnsspWorld:
    project: uuid.UUID
    team: uuid.UUID
    alice: uuid.UUID
    bob: uuid.UUID
    source: uuid.UUID
    leaf: uuid.UUID
    robot: str
    model: dict[str, Any]


async def _tnssp_source(
    db: AsyncSession, project: uuid.UUID, team: uuid.UUID, owner: uuid.UUID, legacy: bool
) -> tuple[Source, GraphEntity]:
    connection = AccountConnection(
        user_id=owner, provider=SourceType.ONSHAPE, status=ConnectionStatus.CONNECTED
    )
    db.add(connection)
    await db.flush()
    connection.secret_ref = f"connection/{connection.id}/onshape"
    source = Source(
        project_id=project, team_id=team, type=SourceType.ONSHAPE, name="CAD",
        status=SourceStatus.CONNECTED, secret_ref=connection.secret_ref,
        connection_id=None if legacy else connection.id, config={"documents": ["doc", "dB"]},
    )  # fmt: skip
    db.add(source)
    await db.flush()
    leaf = GraphEntity(
        project_id=project, source_id=source.id, kind="part", domain=Domain.MECHANICAL,
        origin="connector", name="CAD leaf", external_ref="doc:element:shape",
        attrs={
            "is_assembly": False, "document_id": "doc", "element_id": "element",
            "observed_microversion": "r1",
            "parent_transform": {"length_unit": "mm", "matrix": _TNSSP_IDENTITY},
        },
    )  # fmt: skip
    db.add(leaf)
    await db.commit()
    return source, leaf


async def _tnssp_upload(
    client: AsyncClient, headers: dict[str, str], project: str, content: bytes
) -> str:
    response = await client.post(
        f"/api/v1/projects/{project}/artifacts",
        headers=headers,
        files={"file": ("model.xml", content, "application/xml")},
        data={"media_type": "application/xml"},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["data"]["artifact_id"])


async def _tnssp_world(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    *,
    legacy: bool = False,
) -> _TnsspWorld:
    """Alice's project (Bob a member), a robot, a scene model with one mesh, and a CAD source
    tracking `doc` and `dB` bound to Alice's account connection (none when `legacy`)."""
    alice = await me(client, alice_headers)
    team = (await create_team(client, alice_headers))["id"]
    project = (await create_project(client, alice_headers, team))["id"]
    robot_row = GraphEntity(
        project_id=uuid.UUID(project), kind="physical_robot", domain=Domain.RUNTIME,
        origin="manual", name="Robot",
    )  # fmt: skip
    db.add(robot_row)
    await db.commit()
    robot = str(robot_row.id)
    bob = await me(client, bob_headers)
    await add_member(client, alice_headers, bob_headers, BOB, team)
    source, leaf = await _tnssp_source(
        db, uuid.UUID(project), uuid.UUID(team), uuid.UUID(alice["id"]), legacy
    )
    artifact = await _tnssp_upload(client, alice_headers, project, _TNSSP_URDF)
    mesh = await _tnssp_upload(client, alice_headers, project, STL)
    response = await client.post(
        f"/api/v1/projects/{project}/bench/scene/models",
        headers=alice_headers,
        json={
            "robot_id": robot, "artifact_id": artifact, "name": "model", "format": "urdf",
            "meshes": [{"reference": "a.stl", "artifact_id": mesh}],
        },
    )  # fmt: skip
    assert response.status_code == 201, response.text
    return _TnsspWorld(
        uuid.UUID(project), uuid.UUID(team), uuid.UUID(alice["id"]), uuid.UUID(bob["id"]),
        source.id, leaf.id, robot, response.json()["data"],
    )  # fmt: skip


@pytest.fixture
def _tnssp_no_calls() -> Iterator[respx.Router]:
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=httpx.Response(500))
        yield router
    assert len(router.calls) == 0, f"a spend path made {len(router.calls)} call(s)"


@pytest.fixture
def _tnssp_dispatch(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    dispatch = AsyncMock(return_value=None)
    monkeypatch.setattr(sources, "_dispatch_sync", dispatch)
    return dispatch


@pytest.fixture
def _tnssp_refusals(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def record(_session: Any, *, event_type: str, payload: Any = None, **_rest: Any) -> None:
        if event_type == "connector_budget.refused":
            seen.append(dict(payload or {}))

    monkeypatch.setattr(node_sync_service, "emit_event", record)
    return seen


def _tnssp_routes(world: _TnsspWorld) -> list[tuple[str, str, Any]]:
    base = f"/api/v1/projects/{world.project}"
    key = next(iter(world.model["model"]["meshes"]))
    bindings = {
        "expected_version": world.model["version"],
        "bindings": [{"mesh_key": key, "source_entity_id": str(world.leaf)}],
    }
    imports = {
        "robot_id": world.robot,
        "source_entity_id": str(world.leaf),
        "expected_revision": "r1",
    }
    return [
        ("POST", f"{base}/sources/{world.source}/sync", None),
        ("POST", f"{base}/sources/{world.source}/documents", {"id": "dC"}),
        ("DELETE", f"{base}/sources/{world.source}/documents/dB", None),
        ("PUT", f"{base}/bench/scene/models/{world.model['id']}/cad-bindings", bindings),
        ("POST", f"{base}/bench/scene/cad-imports", imports),
    ]


async def _tnssp_recorded(db: AsyncSession, world: _TnsspWorld) -> tuple[int, list[str], int, int]:
    """(jobs, the tracked documents, pending imports, the model's version): what a refused
    spend must leave as it found it."""
    jobs = await db.scalar(
        select(func.count()).select_from(Job).where(Job.project_id == world.project)
    )
    source = await db.scalar(
        select(Source).where(Source.id == world.source).execution_options(populate_existing=True)
    )
    imports = await db.scalar(
        select(func.count()).select_from(GraphEntity).where(
            GraphEntity.project_id == world.project, GraphEntity.kind == IMPORT_KIND,
            GraphEntity.deleted_at.is_(None),
        )
    )  # fmt: skip
    model = await db.scalar(
        select(GraphEntity.version).where(GraphEntity.id == uuid.UUID(world.model["id"]))
    )
    assert source is not None
    return int(jobs or 0), list(source.config["documents"]), int(imports or 0), int(model or 0)


async def _tnssp_ctx(db: AsyncSession, world: _TnsspWorld, user_id: uuid.UUID) -> ProjectContext:
    project, team, user = (
        await db.get(Project, world.project), await db.get(Team, world.team),
        await db.get(User, user_id),
    )  # fmt: skip
    membership = await db.scalar(
        select(Membership).where(Membership.team_id == world.team, Membership.user_id == user_id)
    )
    assert project is not None and team is not None and user is not None and membership is not None
    return ProjectContext(project=project, team=team, membership=membership, user=user)


async def _tnssp_sol_import(
    app: FastAPI, engine: AsyncEngine, db: AsyncSession, world: _TnsspWorld, user: uuid.UUID
) -> Any:
    """SOL's `bench.import_cad_scene`, approved by `user`: the stored call replayed through the
    registry, with the enqueue SOL's scene turn wires (`routers/sol.create_scene_enqueue`)."""
    ctx = await _tnssp_ctx(db, world, user)
    request: Any = SimpleNamespace(app=app)
    enqueue = create_scene_enqueue(request, BackgroundTasks(), app.state.settings, ctx)
    registry = ToolRegistry()
    maker = async_sessionmaker(engine, expire_on_commit=False)
    for tool in build_bench_scene_tools(maker, world.project, user, enqueue):
        registry.register(tool)
    args = {"robot_id": world.robot, "source_entity_id": str(world.leaf), "expected_revision": "r1"}
    return await registry.invoke_stored(ToolCall(tool="bench.import_cad_scene", args=args))


async def test_a_teammate_is_refused_on_every_spend_path_with_nothing_recorded(
    app: FastAPI,
    engine: AsyncEngine,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnssp_no_calls: respx.Router,
    _tnssp_dispatch: AsyncMock,
    _tnssp_refusals: list[dict[str, Any]],
) -> None:
    world = await _tnssp_world(client, alice_headers, bob_headers, db)
    before = await _tnssp_recorded(db, world)
    assert before[:3] == (0, ["doc", "dB"], 0)
    for method, path, body in _tnssp_routes(world):
        response = await client.request(method, path, headers=bob_headers, json=body)
        assert response.status_code == 403, (method, path, response.text)
        assert response.json()["error"] == {
            **response.json()["error"], "code": "not_connection_owner", "message": _TNSSP_OTHERS,
        }  # fmt: skip
        assert await _tnssp_recorded(db, world) == before, (method, path)
    result = await _tnssp_sol_import(app, engine, db, world, world.bob)
    assert result.ok is False and result.error.code is ToolErrorCode.TOOL_ERROR
    assert await _tnssp_recorded(db, world) == before
    _tnssp_dispatch.assert_not_awaited()
    assert _tnssp_refusals == [{"source_id": str(world.source), "reason": "not_owner"}] * 6


async def test_the_connection_owner_passes_every_spend_path(
    app: FastAPI,
    engine: AsyncEngine,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnssp_no_calls: respx.Router,
    _tnssp_dispatch: AsyncMock,
    _tnssp_refusals: list[dict[str, Any]],
) -> None:
    world = await _tnssp_world(client, alice_headers, bob_headers, db)
    result = await _tnssp_sol_import(app, engine, db, world, world.alice)
    assert result.ok is True, result
    for method, path, body in _tnssp_routes(world):
        response = await client.request(method, path, headers=alice_headers, json=body)
        assert response.status_code in (200, 202), (method, path, response.text)
    assert _tnssp_dispatch.await_count == 5  # the import above queued; the route reuses it
    assert _tnssp_refusals == []


async def test_a_legacy_grant_is_refused_for_everyone_with_the_older_connection_words(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnssp_no_calls: respx.Router,
    _tnssp_dispatch: AsyncMock,
    _tnssp_refusals: list[dict[str, Any]],
) -> None:
    world = await _tnssp_world(client, alice_headers, bob_headers, db, legacy=True)
    path = f"/api/v1/projects/{world.project}/sources/{world.source}/sync"
    for headers in (alice_headers, bob_headers):
        response = await client.post(path, headers=headers)
        assert response.status_code == 403, response.text
        assert response.json()["error"]["message"] == _TNSSP_OLDER
    _tnssp_dispatch.assert_not_awaited()
    assert [r["reason"] for r in _tnssp_refusals] == ["older_connection"] * 2


async def test_a_revoked_source_answers_not_connected(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnssp_no_calls: respx.Router,
    _tnssp_dispatch: AsyncMock,
) -> None:
    world = await _tnssp_world(client, alice_headers, bob_headers, db)
    source = await db.get(Source, world.source)
    assert source is not None
    source.status, source.secret_ref, source.connection_id = SourceStatus.DISCONNECTED, None, None
    await db.commit()
    base = f"/api/v1/projects/{world.project}"
    synced = await client.post(f"{base}/sources/{world.source}/sync", headers=alice_headers)
    assert (synced.status_code, synced.json()["error"]["code"]) == (409, "not_connected")
    node = await client.post(
        f"{base}/entities/{world.leaf}/sync", headers=alice_headers, json={"scope": "unit"}
    )
    assert (node.status_code, node.json()["error"]["code"]) == (409, "not_connected")
    _tnssp_dispatch.assert_not_awaited()


async def test_the_two_reconciles_after_an_approved_write_still_enqueue(
    app: FastAPI,
    engine: AsyncEngine,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnssp_no_calls: respx.Router,
    _tnssp_dispatch: AsyncMock,
    _tnssp_refusals: list[dict[str, Any]],
) -> None:
    world = await _tnssp_world(client, alice_headers, bob_headers, db)
    ctx = await _tnssp_ctx(db, world, world.bob)
    request: Any = SimpleNamespace(app=app)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    after_write = sync_enqueuer(request, BackgroundTasks(), app.state.settings, ctx)
    turn = create_turn_sync(request, app.state.settings, ctx, maker)
    # SOLUSDEV-330: both join the source's one quiet job instead of starting a sync each.
    app.state.arq_pool = pool = AsyncMock()
    for enqueue in (after_write, turn.enqueue):
        async with maker() as session:
            source = await session.get(Source, world.source)
            assert source is not None
            await enqueue(session, source)
    jobs = [call.kwargs["_job_id"] for call in pool.enqueue_job.await_args_list]
    assert len(jobs) == 2 and len(set(jobs)) == 1
    _tnssp_dispatch.assert_not_awaited()
    assert _tnssp_refusals == []
