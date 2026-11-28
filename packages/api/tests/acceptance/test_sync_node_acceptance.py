"""SOLUSDEV-330 P8-32: the P8b server acceptance (spec section 3, P8-32; the user's P8 words).

"Tests on connector fixtures: a change notice with policy tell-me does not sync; with automatic it
syncs only that node; the counter moves by the calls made" (its last clause, the broken link, is
P8-11's). ADR-044 item 6 as amended: only the owner of the account connection may spend it, on
every path that spends. Every scenario runs inside one transport, a catch-all over every host
that answers only from `FakeOnshape`'s recorded fixtures and is counted with its `Meter`; the
counter the Sync section reads is the connector's own call meter over an in-memory ledger. Alice
owns the CAD source's account connection (documents dA and dB), Bob is her teammate, Carol is in
another team. Change notices arrive through the real webhook routes. No model is called: the sync
card is driven through the confirmation gate as a turn dispatches it (model calls 0). Tessellation
is the real child (the OCCT marker). One line per scenario is printed.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final

import httpx
import pytest
import respx
from conftest import BOB, FakeGitHub, add_member, bearer, create_project, create_team, me
from conftest import requires_occt as _tsna_occt
from fastapi import BackgroundTasks, FastAPI
from fixtures.onshape_fake import FakeOnshape, Meter
from fixtures.onshape_sample import STEP_EXPORT
from fixtures.team_installation_seed import SeededTeam, seed_installation, seed_installation_source
from httpx import AsyncClient, Response
from pydantic import SecretStr
from solus_api import models as orm
from solus_api.agent.confirmations import request_confirmation
from solus_api.agent.tools.bench_scene import build_bench_scene_tools
from solus_api.agent.tools.registry import ToolRegistry
from solus_api.agent.tools.shapes import ToolCall, ToolErrorCode, ToolResult
from solus_api.agent.tools.workspace_sync_node import SYNC_NODE, register_sync_node
from solus_api.connectors import runtime, worker
from solus_api.connectors.contracts import Credentials
from solus_api.connectors.registry import build_registry
from solus_api.connectors.runtime import refresh_secret_ref
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.connectors.webhook_token import WEBHOOK_TOKEN_KEY, mint_webhook_token
from solus_api.core.config import Settings
from solus_api.deps import ProjectContext
from solus_api.graph import kinds
from solus_api.graph.read_scope import visibility_attrs
from solus_api.livebench.scene.cad_import import IMPORT_KIND
from solus_api.livebench.twin import twin_meshes
from solus_api.models import GraphEntity, JobStatus, Source, Sync, SyncTrigger
from solus_api.routers.sol import create_scene_enqueue
from solus_api.services.node_sync import staged_review
from solus_api.services.node_sync.node_sync_enqueue import create_node_sync
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_connector_quota import FakeRedis
from test_github_app_webhook_events import SECRET, deliver
from test_node_sync_spend_paths import _TNSSP_URDF, _tnssp_ctx, _tnssp_upload
from test_scene_parser import STL

Maker = async_sessionmaker[AsyncSession]

#: conftest.py holds the one definition of when OCCT is missing; this only gives it its type.
pytestmark: Final[list[pytest.MarkDecorator]] = [_tsna_occt]
_TSNA_CAROL: Final = {
    "sub": "00000000-0000-0000-0000-0000000c0832",
    "email": "carol832@example.com",
}
_TSNA_ACCOUNT: Final = "acct-p832"
_TSNA_PLACEHOLDER: Final = "fixture-not-a-token"  # a placeholder credential, not a real one
_TSNA_SECRET_REF: Final = "source/p832"
_TSNA_WAIT: Final = 90.0  # seconds any wait of this file may take
_TSNA_OTHERS: Final = "This source uses another person's account. Ask them to sync it."
#: The arm as edited upstream: BasePlate renamed (its occurrence goes, a new one appears).
_TSNA_RENAMED: Final = (("PRODUCT('BasePlate','BasePlate'", "PRODUCT('Deck','Deck'"),)
_TSNA_REPORT: list[str] = []


@pytest.fixture(scope="session", autouse=True)
def _tsna_print_report(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    reporter: Any = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None and _TSNA_REPORT:
        for line in ("", "P8-32 sync per node acceptance (model calls 0)", *_TSNA_REPORT):
            reporter.write_line(line)


@pytest.fixture
def settings(settings: Settings, tmp_path: Path) -> Settings:
    """No quiet period (a notice under `automatic` syncs at once), a signed code-host webhook, the
    test's artifacts under its own directory. A person's sync trusts no recorded change signal
    here (shipped: an hour), so each count is what a change costs; scenario 10 runs as shipped."""
    changed = {
        "onshape_quiet_period_seconds": 0, "integration_signal_ttl_seconds": 0,
        "github_app_webhook_secret": SecretStr(SECRET),
        "artifact_local_root": str(tmp_path / "artifacts"),
    }  # fmt: skip
    return settings.model_copy(update=changed)


@dataclass
class _TsnaOnshape(FakeOnshape):
    """The recorded upstream, whose export a later sync can swap for an edited copy of itself."""

    step: str = STEP_EXPORT

    def _handlers(self) -> dict[str, Any]:
        served = {"externaldata": lambda _r: httpx.Response(200, text=self.step)}
        return {**super()._handlers(), **served}

    def change(self, revision: str, edits: Sequence[tuple[str, str]] = ()) -> None:
        """The document changes upstream: a new microversion, and the export edited."""
        step = STEP_EXPORT
        for old, new in edits:
            assert step.count(old) == 1, old
            step = step.replace(old, new)
        self.step = step
        self.bump_microversion(revision)


class _TsnaGit(FakeGitHub):  # type: ignore[misc]  # conftest is untyped
    """The free code host, counting its syncs (it makes no call)."""

    syncs: list[str] = []

    async def sync(self, ctx: Any) -> Any:
        type(self).syncs.append(str(ctx.config.get("repo")))
        return await super().sync(ctx)


@dataclass
class _Tsna:
    app: FastAPI
    client: AsyncClient
    maker: Maker
    router: respx.Router
    fake: _TsnaOnshape
    project: uuid.UUID
    team: uuid.UUID
    alice: uuid.UUID
    bob: uuid.UUID
    cad: uuid.UUID
    token: str
    headers: dict[str, dict[str, str]]
    carol_project: uuid.UUID
    synced: int = 0  # the fixture sync's counted calls
    meter: Meter = field(init=False)

    def __post_init__(self) -> None:
        self.meter = Meter(self.router)

    async def call(
        self, who: str, method: str, *parts: str, body: Any = None, project: Any = None
    ) -> Response:
        url = "/".join((f"/api/v1/projects/{project or self.project}", *parts))
        return await self.client.request(method, url, json=body, headers=self.headers[who])

    async def leaf(self, document: str) -> GraphEntity:
        """The first live leaf of the document, as the fixture sync wrote it."""
        async with self.maker() as db:
            row = await db.scalar(
                select(GraphEntity)
                .where(
                    GraphEntity.source_id == self.cad, GraphEntity.deleted_at.is_(None),
                    GraphEntity.kind == kinds.PART, GraphEntity.origin == "connector",
                    GraphEntity.attrs.contains({"is_assembly": False}),
                    GraphEntity.external_ref.startswith(f"{document}:"),
                )
                .order_by(GraphEntity.external_ref)
                .limit(1)
            )  # fmt: skip
        assert row is not None, document
        return row

    async def section(self, who: str, node: uuid.UUID) -> dict[str, Any]:
        return _tsna_data(await self.call(who, "GET", "entities", str(node), "sync"))

    async def node_sync(self, node: uuid.UUID) -> None:
        """Alice's "Sync this node" (inline in these settings: done when it answers)."""
        body = {"scope": "unit"}
        _tsna_data(await self.call("alice", "POST", "entities", str(node), "sync", body=body), 202)

    async def used(self) -> int:
        """The Sync section's `used`: the owner's ledger as the connector's meter keeps it."""
        cost = (await self.section("alice", (await self.leaf("dA")).id))["cost"]
        assert cost["counted"] is True, cost
        return int(cost["used"])

    async def notice(self, document: str) -> None:
        """One change notice for `document` by the webhook route; a sync it starts is awaited."""
        url = f"/api/v1/webhooks/onshape/{self.cad}/{self.token}"
        answer = await self.client.post(url, json={"documentId": document, "event": "change"})
        assert answer.status_code == 204, answer.text
        task = worker._INLINE_QUIET.get(self.cad)
        if task is not None:
            await asyncio.wait_for(task, _TSNA_WAIT)

    async def sync(self, unit: str | None = None) -> uuid.UUID:
        """An ordinary sync, as the worker runs one, through the app's registry and cache."""
        done = await worker.execute_source_sync(
            sessionmaker=self.maker, registry=self.app.state.connector_registry,
            secret_store=self.app.state.secret_store, source_id=self.cad,
            store=getattr(self.app.state, "integration_store", None), unit_key=unit,
        )  # fmt: skip
        assert done is not None
        return done


@pytest.fixture
async def tsna(
    app: FastAPI,
    client: AsyncClient,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> AsyncIterator[_Tsna]:
    """Alice's project with Bob a member, a CAD source on Alice's account connection synced from
    the fixtures, Carol's own team and project; the whole test inside the transport."""
    maker: Maker = async_sessionmaker(engine, expire_on_commit=False)
    carol = bearer(_TSNA_CAROL["sub"], _TSNA_CAROL["email"])
    alice, bob = [uuid.UUID((await me(client, h))["id"]) for h in (alice_headers, bob_headers)]
    team = await create_team(client, alice_headers)
    project = uuid.UUID((await create_project(client, alice_headers, team["id"]))["id"])
    await add_member(client, alice_headers, bob_headers, BOB, team["id"])
    await me(client, carol)
    other = await create_project(client, carol, (await create_team(client, carol, name="B"))["id"])
    cad, token = await _tsna_source(maker, project, uuid.UUID(team["id"]), alice)
    await _tsna_wire(app)
    who = {"alice": alice_headers, "bob": bob_headers, "carol": carol, "none": {}}
    fake = _TsnaOnshape(poll_depth=0)
    async with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        router.route().mock(side_effect=fake)
        bench = _Tsna(
            app, client, maker, router, fake, project, uuid.UUID(team["id"]), alice, bob, cad,
            token, who, uuid.UUID(other["id"]),
        )  # fmt: skip
        bench.meter.reset()
        await bench.sync()
        bench.synced = bench.meter.counted
        try:
            yield bench
        finally:
            await asyncio.wait_for(staged_review.review_runner(app.state).aclose(), _TSNA_WAIT)
            await twin_meshes.close_process_runner()
    assert fake.unhandled == []


async def _tsna_source(
    maker: Maker, project: uuid.UUID, team: uuid.UUID, alice: uuid.UUID
) -> tuple[uuid.UUID, str]:
    """The CAD source (dA, dB) on Alice's connection; everyone consents, so events are rows."""
    token, digest = mint_webhook_token()
    async with maker() as db:
        await db.execute(update(orm.User).values(data_collection_consent=True))
        connection = orm.AccountConnection(
            user_id=alice, provider=orm.SourceType.ONSHAPE, status=orm.ConnectionStatus.CONNECTED,
            account_external_id=_TSNA_ACCOUNT, secret_ref=_TSNA_SECRET_REF,
        )  # fmt: skip
        db.add(connection)
        await db.flush()
        source = Source(
            project_id=project, team_id=team, type=orm.SourceType.ONSHAPE, name="arm cad",
            status=orm.SourceStatus.CONNECTED, secret_ref=_TSNA_SECRET_REF,
            config={"documents": ["dA", "dB"], WEBHOOK_TOKEN_KEY: digest},
            account_external_id=_TSNA_ACCOUNT, connection_id=connection.id,
        )  # fmt: skip
        db.add(source)
        await db.commit()
    return source.id, token


async def _tsna_wire(app: FastAPI) -> None:
    """The app's own registry rebuilt over an in-memory ledger (so the connector's meter
    counts), the free code host faked, and a secret store holding the source's placeholder."""
    redis = FakeRedis()
    app.state.redis = redis
    registry = build_registry(app.state.settings, redis=redis, cache=app.state.integration_cache)
    registry.register("github", _TsnaGit)
    app.state.connector_registry = registry
    app.state.secret_store = InMemorySecretStore()
    for ref in (_TSNA_SECRET_REF, refresh_secret_ref(_TSNA_SECRET_REF)):
        await app.state.secret_store.put(ref, _TSNA_PLACEHOLDER)
    _TsnaGit.syncs = []


def _tsna_data(answer: Response, status: int = 200) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    data: dict[str, Any] = answer.json()["data"]
    return data


async def _tsna_count(t: _Tsna, model: Any, *where: Any) -> int:
    async with t.maker() as db:
        return int(await db.scalar(select(func.count()).select_from(model).where(*where)) or 0)


async def _tsna_recorded(t: _Tsna) -> tuple[int, ...]:
    """(jobs, syncs, reviews, policy rows, cards, pending imports): what a refusal leaves."""
    return (
        await _tsna_count(t, orm.Job, orm.Job.project_id == t.project),
        await _tsna_count(t, Sync, Sync.project_id == t.project),
        await _tsna_count(t, orm.NodeSyncReview, orm.NodeSyncReview.project_id == t.project),
        await _tsna_count(t, orm.SourceSyncUnit, orm.SourceSyncUnit.policy.is_not(None)),
        await _tsna_count(t, orm.ToolConfirmation, orm.ToolConfirmation.project_id == t.project),
        await _tsna_count(t, GraphEntity, GraphEntity.kind == IMPORT_KIND),
    )


async def _tsna_rows(t: _Tsna, document: str) -> list[tuple[Any, ...]]:
    where = (GraphEntity.source_id == t.cad, GraphEntity.external_ref.startswith(f"{document}:"))
    async with t.maker() as db:
        rows = await db.scalars(select(GraphEntity).where(*where).order_by(GraphEntity.id))
        return [(r.id, r.name, r.version, r.attrs, r.deleted_at, r.updated_at) for r in rows]


async def _tsna_cursor(t: _Tsna) -> dict[str, Any]:
    async with t.maker() as db:
        source = await db.get(Source, t.cad)
        assert source is not None
        return dict(source.cursor["microversions"])


async def _tsna_syncs(t: _Tsna, source: uuid.UUID | None = None) -> list[Sync]:
    ordered = select(Sync).where(Sync.source_id == (source or t.cad)).order_by(Sync.started_at)
    async with t.maker() as db:
        return list(await db.scalars(ordered))


def _tsna_documents(t: _Tsna, start: int) -> set[str]:
    """The documents the transport was asked about since call `start`."""
    paths = [call.request.url.path for call in list(t.router.calls)[start:]]
    return {path.split("/d/", 1)[1].split("/", 1)[0] for path in paths if "/d/" in path}


async def _tsna_marks(t: _Tsna) -> list[tuple[str, str, str, str]]:
    """The marked units Alice's canvas reads: (source, unit, via, policy)."""
    marks = _tsna_data(await t.call("alice", "GET", "sources", "sync-marks"))
    return [(u["source_id"], u["unit_key"], u["via"], u["policy"]) for u in marks["units"]]


async def _tsna_policy(t: _Tsna, who: str, source: uuid.UUID, unit: str, policy: str) -> Response:
    path = ("sources", str(source), "sync-units", unit, "policy")
    return await t.call(who, "PUT", *path, body={"policy": policy})


async def _tsna_review(t: _Tsna, who: str, node: uuid.UUID) -> dict[str, Any]:
    """A review of the node, waited for; its ReviewOut."""
    started = _tsna_data(await t.call(who, "POST", "entities", str(node), "sync", "review"), 202)
    await asyncio.wait_for(staged_review.review_runner(t.app.state).idle(), _TSNA_WAIT)
    return _tsna_data(await t.call(who, "GET", "sync-reviews", started["review_id"]))


async def _tsna_twin(t: _Tsna) -> set[tuple[str, str]]:
    """The twin draws one element of each document (a mesh row each, as a request leaves it)."""
    leaves, scope = [await t.leaf("dA"), await t.leaf("dB")], (t.project, t.team, t.alice)
    async with t.maker() as db:
        await twin_meshes.queue_element_meshes(db, scope=scope, leaves=leaves, capped=False)
        await db.commit()
    return await _tsna_meshes(t)


async def _tsna_meshes(t: _Tsna) -> set[tuple[str, str]]:
    mesh = orm.CadTwinMesh
    query = select(mesh.document_key, mesh.export_revision).where(mesh.source_id == t.cad)
    async with t.maker() as db:
        return {(str(doc), str(rev)) for doc, rev in (await db.execute(query)).tuples()}


async def _tsna_tessellate(t: _Tsna, document: str, revision: str) -> str:
    """Run the queued mesh of `document` at `revision` as its job would; its status."""
    mesh = orm.CadTwinMesh
    where = (mesh.source_id == t.cad, mesh.document_key == document)
    async with t.maker() as db:
        row = await db.scalar(select(mesh).where(*where, mesh.export_revision == revision))
    assert row is not None and row.status == "queued", (document, revision)
    await twin_meshes.prepare_mesh(twin_meshes.MeshJobDeps.of_app(t.app.state), row.id)
    async with t.maker() as db:
        done = await db.get(mesh, row.id)
    assert done is not None
    return done.status


async def test_1_a_tell_me_notice_marks_the_node_and_syncs_nothing(tsna: _Tsna) -> None:
    t = tsna
    leaf_a, leaf_b = await t.leaf("dA"), await t.leaf("dB")
    before = await _tsna_recorded(t)
    t.fake.change("111111111111")  # dA really changed upstream
    t.meter.reset()

    await t.notice("dA")

    assert (t.meter.attempts, t.meter.oauth) == (0, 0)
    assert await _tsna_recorded(t) == before  # no job, no Sync row
    assert await _tsna_marks(t) == [(str(t.cad), "dA", "webhook", "tell_me")]
    badges = _tsna_data(await t.call("alice", "GET", "sources", "sync-marks"))["entity_ids"]
    assert str(leaf_a.id) in badges and str(leaf_b.id) not in badges
    section = await t.section("alice", leaf_a.id)
    assert (section["sync_policy"], section["policy_default"]) == ("tell_me", True)
    assert section["source_changed"]["via"] == "webhook"
    assert (await t.section("alice", leaf_b.id))["source_changed"] is None
    _TSNA_REPORT.append(f"1 tell-me notice: 0 calls, rows {before} unchanged, badge on dA only")


async def test_2_under_automatic_a_change_notice_syncs_only_that_node(tsna: _Tsna) -> None:
    t = tsna
    assert (await _tsna_policy(t, "alice", t.cad, "dA", "automatic")).status_code == 200
    meshes = await _tsna_twin(t)
    b_rows, b_cursor = await _tsna_rows(t, "dB"), (await _tsna_cursor(t))["dB"]
    t.fake.change("222222222222")
    start = len(t.router.calls)
    t.meter.reset()

    await t.notice("dA")

    spent = t.meter.counted
    assert spent > 0 and _tsna_documents(t, start) == {"dA"}
    last = (await _tsna_syncs(t))[-1]
    assert (last.status, last.unit_key, last.trigger) == (
        JobStatus.SUCCEEDED, "dA", SyncTrigger.WEBHOOK,
    )  # fmt: skip
    assert await _tsna_rows(t, "dB") == b_rows
    assert await _tsna_cursor(t) == {"dA": "222222222222", "dB": b_cursor}
    assert await _tsna_marks(t) == []
    new = await _tsna_meshes(t) - meshes  # sync-time capture: dA's element at its new revision
    assert [doc for doc, _ in new] == ["dA"]
    t.meter.reset()
    assert await _tsna_tessellate(t, *next(iter(new))) == "ready"
    assert (t.meter.attempts, t.meter.oauth) == (0, 0)  # the mesh read the stored export
    _TSNA_REPORT.append(f"2 automatic: {spent} calls on dA only, dB rows equal, 1 mesh, 0 calls")


async def test_3_the_counter_moves_by_the_calls_made(tsna: _Tsna) -> None:
    t = tsna
    leaf = await t.leaf("dA")
    first = (await t.section("alice", leaf.id))["cost"]
    assert first["used"] == t.synced > 0  # the fixture sync's calls, on Alice's ledger
    t.fake.change("333333333333")
    t.meter.reset()

    await t.node_sync(leaf.id)

    spent = t.meter.counted
    assert 0 < spent <= first["estimate"]  # the estimate is an upper bound
    assert await t.used() == first["used"] + spent
    t.meter.reset()  # a sync that finds nothing changed still spends its probes
    await t.node_sync(leaf.id)
    probes = t.meter.counted
    assert await t.used() == first["used"] + spent + probes
    _TSNA_REPORT.append(
        f"3 counter: {first['used']} +{spent} (up to {first['estimate']}) +{probes}"
    )


async def test_4_review_then_apply_spends_once_and_the_twin_follows(tsna: _Tsna) -> None:
    t = tsna
    leaf, used, meshes = await t.leaf("dA"), await t.used(), await _tsna_twin(t)
    t.fake.change("444444444444")
    t.meter.reset()

    review = await _tsna_review(t, "alice", leaf.id)

    spent = t.meter.counted
    assert (review["state"], review["calls"]) == ("ready", spent) and spent > 0
    assert await t.used() == used + spent
    b_rows, before = await _tsna_rows(t, "dB"), await _tsna_recorded(t)
    t.meter.reset()
    applied = await t.call("alice", "POST", "sync-reviews", review["review_id"], "apply")
    job = uuid.UUID(_tsna_data(applied, 202)["job_id"])
    new = await _tsna_meshes(t) - meshes  # the finish queued dA's element at its new revision
    assert [doc for doc, _ in new] == ["dA"]
    assert await _tsna_tessellate(t, *next(iter(new))) == "ready"

    assert (t.meter.attempts, t.meter.oauth) == (0, 0)  # Apply, its finish and the mesh
    assert await t.used() == used + spent
    (sync,) = [s for s in await _tsna_syncs(t) if s.job_id == job]
    assert (sync.status, sync.unit_key, sync.trigger) == (
        JobStatus.SUCCEEDED, "dA", SyncTrigger.MANUAL,
    )  # fmt: skip
    assert (await _tsna_cursor(t))["dA"] == "444444444444"
    assert await _tsna_rows(t, "dB") == b_rows
    read = _tsna_data(await t.call("alice", "GET", "sync-reviews", review["review_id"]))
    assert read["state"] == "applied"
    after = await _tsna_recorded(t)
    _TSNA_REPORT.append(f"4 review {spent} calls, apply 0, mesh ready; rows {before} -> {after}")


async def _tsna_scene(t: _Tsna) -> tuple[str, dict[str, Any]]:
    """Alice's robot and a scene model with one mesh (the import and bind routes need them)."""
    async with t.maker() as db:
        robot = GraphEntity(
            project_id=t.project, kind="physical_robot", domain=orm.Domain.RUNTIME,
            origin="manual", name="Robot",
        )  # fmt: skip
        db.add(robot)
        await db.commit()
    alice, project = t.headers["alice"], str(t.project)
    artifact = await _tnssp_upload(t.client, alice, project, _TNSSP_URDF)
    mesh = await _tnssp_upload(t.client, alice, project, STL)
    body = {
        "robot_id": str(robot.id), "artifact_id": artifact, "name": "model", "format": "urdf",
        "meshes": [{"reference": "a.stl", "artifact_id": mesh}],
    }  # fmt: skip
    made = await t.call("alice", "POST", "bench", "scene", "models", body=body)
    return str(robot.id), _tsna_data(made, 201)


def _tsna_spends(t: _Tsna, leaf: GraphEntity, robot: str, model: dict[str, Any]) -> list[Any]:
    """Every route that spends a metered source's calls: (method, path, body)."""
    cad, node = str(t.cad), str(leaf.id)
    key = next(iter(model["model"]["meshes"]))
    bindings = [{"mesh_key": key, "source_entity_id": node}]
    bind = {"expected_version": model["version"], "bindings": bindings}
    revision = str(leaf.attrs["observed_microversion"])
    imports = {"robot_id": robot, "source_entity_id": node, "expected_revision": revision}
    return [
        ("POST", ("entities", node, "sync"), {"scope": "unit"}),  # Sync this node
        ("POST", ("sources", cad, "sync"), None),  # Sync now
        ("POST", ("sources", cad, "documents"), {"id": "dC"}),  # adding a document
        ("DELETE", ("sources", cad, "documents", "dB"), None),  # removing one
        ("PUT", ("bench", "scene", "models", model["id"], "cad-bindings"), bind),
        ("POST", ("bench", "scene", "cad-imports"), imports),
        ("POST", ("entities", node, "sync", "review"), None),  # Review changes
        ("PUT", ("sources", cad, "sync-units", "dA", "policy"), {"policy": "automatic"}),
    ]


async def _tsna_sol_import(t: _Tsna, ctx: ProjectContext, args: dict[str, Any]) -> ToolResult:
    """SOL's `bench.import_cad_scene`, approved by Bob, with the enqueue a scene turn wires."""
    request: Any = SimpleNamespace(app=t.app)
    enqueue = create_scene_enqueue(request, BackgroundTasks(), t.app.state.settings, ctx)
    registry = ToolRegistry()
    for tool in build_bench_scene_tools(t.maker, t.project, t.bob, enqueue):
        registry.register(tool)
    return await registry.invoke_stored(ToolCall(tool="bench.import_cad_scene", args=args))


async def _tsna_card(t: _Tsna, ctx: ProjectContext, node: uuid.UUID) -> Any:
    """Bob's `workspace.sync_node` call through the confirmation gate, as a turn dispatches it."""
    request: Any = SimpleNamespace(app=t.app)
    link = create_node_sync(request, BackgroundTasks(), t.app.state.settings, ctx)
    registry = ToolRegistry()
    register_sync_node(registry, t.maker, t.project, user_id=t.bob, link=link)
    async with t.maker() as session:
        parked = await request_confirmation(
            session, registry, ToolCall(tool=SYNC_NODE, args={"entity_id": str(node)}),
            project_id=t.project, team_id=t.team, user_id=t.bob,
        )  # fmt: skip
        await session.commit()
    return parked


async def test_5_a_teammate_cannot_spend_the_owners_calls_on_any_path(tsna: _Tsna) -> None:
    t = tsna
    leaf = await t.leaf("dA")
    robot, model = await _tsna_scene(t)
    spends = _tsna_spends(t, leaf, robot, model)
    before, kept = await _tsna_recorded(t), await _tsna_cursor(t)
    t.fake.change("555555555555")
    t.meter.reset()

    for method, path, body in spends:
        answer = await t.call("bob", method, *path, body=body)
        assert answer.status_code == 403, (method, path, answer.text)
        error = answer.json()["error"]
        assert (error["code"], error["message"]) == ("not_connection_owner", _TSNA_OTHERS), path
        assert await _tsna_recorded(t) == before, (method, path)
    world: Any = SimpleNamespace(project=t.project, team=t.team)
    async with t.maker() as db:
        ctx = await _tnssp_ctx(db, world, t.bob)
    imported = await _tsna_sol_import(t, ctx, spends[5][2])
    assert imported.ok is False and imported.error is not None
    assert imported.error.code is ToolErrorCode.TOOL_ERROR
    card = await _tsna_card(t, ctx, leaf.id)
    assert card.confirmation_id is None and card.result.error is not None
    refusal = (card.result.error.code, card.result.error.message)
    assert refusal == (ToolErrorCode.UNAUTHORIZED, _TSNA_OTHERS)

    assert (t.meter.attempts, t.meter.oauth) == (0, 0)
    assert await _tsna_recorded(t) == before
    async with t.maker() as db:
        source = await db.get(Source, t.cad)
    assert source is not None and source.config["documents"] == ["dA", "dB"]
    assert await _tsna_cursor(t) == kept
    version = (GraphEntity.id == uuid.UUID(model["id"]), GraphEntity.version == model["version"])
    assert await _tsna_count(t, GraphEntity, *version) == 1  # the scene model was not bound
    event = orm.DataEvent
    budget = select(event.payload).where(event.event_type == "connector_budget.refused")
    async with t.maker() as db:
        refused = [dict(row) for row in await db.scalars(budget)]
    assert refused == [{"source_id": str(t.cad), "reason": "not_owner"}] * (len(spends) + 2)
    _TSNA_REPORT.append(f"5 teammate: {len(spends) + 2} paths refused, 0 calls, rows {before}")


async def _tsna_git(t: _Tsna) -> tuple[uuid.UUID, int]:
    """A repository on Alice's team's code-host installation, in her project."""
    async with t.maker() as db:
        team, project, alice = (
            await db.get(orm.Team, t.team), await db.get(orm.Project, t.project),
            await db.get(orm.User, t.alice),
        )  # fmt: skip
        assert team and project and alice
        seeded = SeededTeam(team=team, users={orm.Role.OWNER: alice}, project=project)
        installation = await seed_installation(db, seeded)
        git = await seed_installation_source(db, seeded, repo="acme/robot", created_by=alice)
        await db.commit()
    return git.id, installation.external_installation_id


async def _tsna_push(t: _Tsna, installation: int) -> None:
    head = {"ref": "refs/heads/main", "repository": {"full_name": "acme/robot"}}
    assert await deliver(t.client, "push", {**head, "installation": {"id": installation}}) == 204


async def test_6_a_free_source_syncs_on_a_push_by_default_and_waits_once_set_to_tell_me(
    tsna: _Tsna, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = tsna

    async def minted(_ref: str) -> Credentials:
        return Credentials(token=_TSNA_PLACEHOLDER)

    monkeypatch.setattr(runtime, "resolve_installation_credentials", minted)
    git, installation = await _tsna_git(t)
    t.meter.reset()

    await _tsna_push(t, installation)

    (synced,) = await _tsna_syncs(t, git)
    assert (synced.status, synced.trigger, _TsnaGit.syncs) == (
        JobStatus.SUCCEEDED, SyncTrigger.WEBHOOK, ["acme/robot"],
    )  # fmt: skip
    assert await _tsna_marks(t) == []
    assert (await _tsna_policy(t, "bob", git, "-", "tell_me")).status_code == 200

    await _tsna_push(t, installation)

    assert len(await _tsna_syncs(t, git)) == 1 and _TsnaGit.syncs == ["acme/robot"]
    assert await _tsna_marks(t) == [(str(git), "", "push", "tell_me")]
    assert (t.meter.attempts, t.meter.oauth) == (0, 0)
    _TSNA_REPORT.append("6 free source: a push synced it (1 Sync); on tell-me a push marked it")


def _tsna_reads(t: _Tsna, node: str, review: str) -> list[tuple[str, tuple[str, ...], Any]]:
    cad = str(t.cad)
    return [
        ("GET", ("entities", node, "sync"), None),
        ("GET", ("sources", "sync-marks"), None),
        ("PUT", ("sources", cad, "sync-units", "dA", "policy"), {"policy": "tell_me"}),
        ("POST", ("entities", node, "sync"), {"scope": "unit"}),
        ("POST", ("entities", node, "sync", "review"), None),
        ("GET", ("sync-reviews", review), None),
        ("POST", ("sync-reviews", review, "apply"), None),
    ]


async def test_7_another_team_reads_nothing_a_teammate_only_their_own(tsna: _Tsna) -> None:
    t = tsna
    leaf, hidden = await t.leaf("dA"), await t.leaf("dB")
    async with t.maker() as db:  # Alice keeps dB's leaf out of the graph (decision 17)
        row = await db.get(GraphEntity, hidden.id)
        assert row is not None
        row.attrs = {**row.attrs, **visibility_attrs(in_graph=False, onboarded_by=t.alice)}
        await db.commit()
    review = await _tsna_review(t, "alice", leaf.id)
    before = await _tsna_recorded(t)
    t.meter.reset()

    for method, path, body in _tsna_reads(t, str(leaf.id), review["review_id"]):
        for project in (t.project, t.carol_project):  # her own project, with Alice's ids
            answer = await t.call("carol", method, *path, body=body, project=project)
            if project == t.carol_project and path == ("sources", "sync-marks"):
                assert _tsna_data(answer) == {"units": [], "entity_ids": [], "more": False}
                continue  # her own project's marks: none of Alice's
            assert answer.status_code == 404, (method, path, answer.text)
            assert answer.json()["error"]["code"] == "not_found"
        anonymous = await t.call("none", method, *path, body=body)
        assert anonymous.status_code == 401, (method, path)
    mine = await t.call("bob", "GET", "sync-reviews", review["review_id"])
    unseen = await t.call("bob", "GET", "entities", str(hidden.id), "sync")
    assert (mine.status_code, unseen.status_code) == (404, 404)
    assert (await t.section("alice", hidden.id))["entity_id"] == str(hidden.id)

    assert (t.meter.attempts, t.meter.oauth) == (0, 0)
    assert await _tsna_recorded(t) == before
    _TSNA_REPORT.append(f"7 team B: 7 routes x 2 projects 404, unsigned 401, 0 calls, {before}")


async def test_8_a_unit_sync_that_changes_nothing_takes_the_mark_off(
    tsna: _Tsna, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = tsna
    leaf = await t.leaf("dA")
    await t.notice("dA")  # tell me (the default): marked
    assert [unit for _, unit, _, _ in await _tsna_marks(t)] == ["dA"]
    hub, frames, seen = t.app.state.graph_hub, [], asyncio.Event()
    publish = hub.publish_to

    async def spy(target: Any, frame: Any) -> None:
        sent = frame if isinstance(frame, dict) else frame.model_dump(mode="json")
        if sent.get("type") == "graph.changed" and sent.get("source_id") == str(t.cad):
            frames.append(sent)
            seen.set()
        await publish(target, frame)

    monkeypatch.setattr(hub, "publish_to", spy)
    used = await t.used()
    t.meter.reset()

    await t.node_sync(leaf.id)
    await asyncio.wait_for(seen.wait(), _TSNA_WAIT)

    last = (await _tsna_syncs(t))[-1]
    assert (last.status, last.unit_key, last.unchanged) == (JobStatus.SUCCEEDED, "dA", True)
    assert await _tsna_marks(t) == []
    section = await t.section("alice", leaf.id)
    assert (section["source_changed"], section["checked"]) == (None, True)
    assert any(set(frame["counts"].values()) == {0} for frame in frames), frames
    assert await t.used() == used + t.meter.counted
    _TSNA_REPORT.append(f"8 unchanged unit sync: {t.meter.counted} probe, mark off, 0-count frame")


def _tsna_hold(monkeypatch: pytest.MonkeyPatch) -> tuple[asyncio.Event, asyncio.Event]:
    """Hold the first begun sync that carries a job (the Apply's) until the test releases it."""
    entered, release, real = asyncio.Event(), asyncio.Event(), runtime._begin_sync

    async def held(
        maker: Any, source_id: uuid.UUID, trigger: SyncTrigger, job_id: uuid.UUID | None,
        unit_key: str | None = None,
    ) -> Any:  # fmt: skip
        begun = await real(maker, source_id, trigger, job_id, unit_key)
        if job_id is not None and not entered.is_set():
            entered.set()
            await asyncio.wait_for(release.wait(), _TSNA_WAIT)
        return begun

    monkeypatch.setattr(runtime, "_begin_sync", held)
    return entered, release


async def test_9_an_ordinary_sync_beside_a_waiting_apply_makes_it_stale(
    tsna: _Tsna, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = tsna
    t.fake.change("999999999902")
    review = await _tsna_review(t, "alice", (await t.leaf("dA")).id)
    entered, release = _tsna_hold(monkeypatch)
    path = ("sync-reviews", review["review_id"], "apply")
    applying = asyncio.create_task(t.call("alice", "POST", *path))
    await asyncio.wait_for(entered.wait(), _TSNA_WAIT)
    t.fake.change("999999999903", _TSNA_RENAMED)  # newer than the review's copy

    await t.sync("dA")  # an ordinary sync of the unit lands while the Apply waits
    newer = (await _tsna_rows(t, "dA"), await _tsna_cursor(t))
    release.set()
    job_id = uuid.UUID(_tsna_data(await asyncio.wait_for(applying, _TSNA_WAIT), 202)["job_id"])

    assert (await _tsna_rows(t, "dA"), await _tsna_cursor(t)) == newer  # nothing landed
    assert newer[1]["dA"] == "999999999903"
    assert any(row[1] == "Deck" and row[4] is None for row in newer[0])
    (sync,) = [s for s in await _tsna_syncs(t) if s.job_id == job_id]
    async with t.maker() as db:
        job, source = await db.get(orm.Job, job_id), await db.get(Source, t.cad)
        stored = await db.get(orm.NodeSyncReview, uuid.UUID(review["review_id"]))
    assert job is not None and (job.error or {}).get("code") == "review_stale"
    assert (sync.status, job.status) == (JobStatus.FAILED, JobStatus.FAILED)
    assert source is not None and source.status is orm.SourceStatus.CONNECTED
    assert stored is not None and (stored.state, stored.reason, stored.result) == (
        "failed", "review_stale", None,
    )  # fmt: skip
    _TSNA_REPORT.append("9 stale apply: the ordinary sync's rows and cursor stand; review_stale")


@pytest.mark.parametrize("step", ["sync", "review"])
async def test_10_after_a_change_notice_the_persons_sync_fetches_the_change(
    tsna: _Tsna, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """As shipped a person's sync trusts a recorded change signal for an hour; after a change
    notice "Sync this node" and "Review changes" must still ask, never skip it as unchanged."""
    t = tsna
    monkeypatch.setattr(t.app.state.settings, "integration_signal_ttl_seconds", 3600)  # shipped
    leaf = await t.leaf("dA")
    t.fake.change("101010101010")
    await t.notice("dA")  # tell me: Source changed
    assert await _tsna_marks(t) == [(str(t.cad), "dA", "webhook", "tell_me")]
    t.meter.reset()

    if step == "sync":
        await t.node_sync(leaf.id)
        assert t.meter.counted > 0 and (await _tsna_cursor(t))["dA"] == "101010101010"
        assert await _tsna_marks(t) == []
    else:
        review = await _tsna_review(t, "alice", leaf.id)
        assert review["calls"] == t.meter.counted > 0 and review["state"] == "ready"
    _TSNA_REPORT.append(f"10 {step} after a notice, shipped window: {t.meter.counted} calls")
