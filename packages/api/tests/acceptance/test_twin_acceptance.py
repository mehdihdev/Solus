"""SOLUSDEV-330 P8-11: the P8a server acceptance (spec section 3, P8-11; the user's P8 words).

"Live Bench makes no connector call", "No Onshape call outside recorded fixtures", and decision
17: "The bench add menu, the picker, sessions, runs and telemetry show hardware that is not in the
graph only to the person who onboarded it". Every scenario runs inside one transport, a catch-all
over every host that answers only from `FakeOnshape`'s recorded fixtures; the CAD source is synced
from those fixtures (counted apart) and every other step runs sealed: the connector's client and
its token request record and raise, the registry's scoped factory records and raises, the sync
enqueue is recorded, and the transport's calls are counted. Each scenario reads as Alice (who
onboarded the hidden hardware), Bob (a teammate) and Carol (another team). No model is called: no
turn runs, a stopped run's write-up goes to a stub, and no usage debit is written. Tessellation is
the real child (the OCCT marker). One line per scenario is printed.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

import httpx
import pytest
import respx
from conftest import BOB, add_member, bearer, create_project, create_team, me
from conftest import requires_occt as _tta_occt
from fastapi import FastAPI
from fixtures.fake_arm import FakeArm, seed_fake_arm
from fixtures.onshape_fake import FakeOnshape
from fixtures.onshape_sample import STEP_EXPORT
from httpx import AsyncClient, Response
from solus_api.agent.tools.hardware_cards import LINK_PART
from solus_api.connectors import worker
from solus_api.connectors.httpcache import InMemoryCacheStore
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.runtime import refresh_secret_ref
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.graph import kinds
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import visibility_attrs
from solus_api.linking.linker import RELATION_SAME_AS
from solus_api.livebench.twin import twin_mesh_purge, twin_meshes
from solus_api.models import (
    AccountConnection,
    Artifact,
    ArtifactStorage,
    CadTwinMesh,
    ConnectionStatus,
    CreditLedger,
    CreditTxnType,
    Domain,
    GraphEdge,
    GraphEntity,
    Source,
    SourceStatus,
    SourceType,
    SyncTrigger,
    User,
)
from solus_api.routers import sources as sources_router
from solus_api.services.connections import revoke_connection
from solus_contracts.relations import EdgeEvidence, EvidenceKind
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_hardware_cards import _approve, _cards, _park, _ran
from test_stall_replay import FIXTURES, RECORDING, _Gate, _gate_the_transport, _replay_body

Maker = async_sessionmaker[AsyncSession]

#: conftest.py holds the one definition of when OCCT is missing; this only gives it its type.
_TTA_REQUIRES_OCCT: pytest.MarkDecorator = _tta_occt
_TTA_CAROL: Final = {"sub": "00000000-0000-0000-0000-0000000c0811", "email": "carol811@example.com"}
_TTA_DAVE: Final = {"sub": "00000000-0000-0000-0000-0000000d0811", "email": "dave811@example.com"}
_TTA_ACCOUNT: Final = "acct-p811"
_TTA_HIDDEN: Final = "Secret gripper servo"
_TTA_WAIT_S: Final = 90.0
_TTA_ARM: Final = ("dA:e1:Bracket", "dA:e1:Bracket/BasePlate", "dA:e1:Bracket/PegPair/Peg[0]")
_TTA_PEG1: Final = "dA:e1:Bracket/PegPair/Peg[1]"
#: The re-synced arm: BasePlate renamed (its occurrence is gone, a new one appears), Peg[0] moved.
_TTA_RENAMED: Final = (("PRODUCT('BasePlate','BasePlate'", "PRODUCT('Deck','Deck'"),)
_TTA_MOVED: Final = (("CARTESIAN_POINT('',(5.,8.,5.))", "CARTESIAN_POINT('',(5.,30.,5.))"),)
_TTA_REPORT: list[str] = []


@pytest.fixture(scope="session", autouse=True)
def _tta_print_report(request: pytest.FixtureRequest) -> Iterator[None]:
    yield
    reporter: Any = request.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None and _TTA_REPORT:
        for line in ("", "P8-11 twin acceptance (model calls 0)", *_TTA_REPORT):
            reporter.write_line(line)


@dataclass
class _TtaOnshape(FakeOnshape):
    """The recorded upstream, whose export a re-sync can swap for an edited copy of itself."""

    step: str = STEP_EXPORT

    def _handlers(self) -> dict[str, Any]:
        served = {"externaldata": lambda _r: httpx.Response(200, text=self.step)}
        return {**super()._handlers(), **served}


@dataclass
class _TtaSeal:
    """What the sealed stretches of a scenario reached: all four must stay empty or zero."""

    calls: int = 0
    reached: list[str] = field(default_factory=list)
    builds: list[Any] = field(default_factory=list)
    syncs: list[Any] = field(default_factory=list)

    def assert_none(self) -> None:
        assert (self.calls, self.reached, self.builds, self.syncs) == (0, [], [], [])


class _TtaStore:
    """An artifact store in memory that records every delete."""

    backend = ArtifactStorage.LOCAL

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.deleted: list[str] = []

    async def put(self, key: str, data: bytes) -> None:
        self.blobs[key] = data

    async def get(self, key: str) -> bytes:
        return self.blobs[key]

    async def delete(self, key: str) -> None:
        self.deleted.append(key)
        self.blobs.pop(key, None)


@dataclass
class _Tta:
    app: FastAPI
    client: AsyncClient
    maker: Maker
    router: respx.Router
    fake: _TtaOnshape
    secrets: InMemorySecretStore
    project: uuid.UUID
    team: uuid.UUID
    alice_id: uuid.UUID
    arm: FakeArm
    headers: dict[str, dict[str, str]]
    carol_project: uuid.UUID
    sources: list[uuid.UUID] = field(default_factory=list)
    synced: list[int] = field(default_factory=list)  # each fixture sync's transport calls
    prepared: list[uuid.UUID] = field(default_factory=list)
    ready: asyncio.Event = field(default_factory=asyncio.Event)

    def url(self, *parts: str, project: uuid.UUID | None = None) -> str:
        return "/".join((f"/api/v1/projects/{project or self.project}/bench", *parts))

    async def get(self, who: str, *parts: str, **params: Any) -> Response:
        return await self.client.get(self.url(*parts), params=params, headers=self.headers[who])

    async def post(self, who: str, *parts: str, body: Any = None) -> Response:
        return await self.client.post(self.url(*parts), json=body, headers=self.headers[who])

    async def node(self, ref: str, source: int = 0) -> GraphEntity:
        async with self.maker() as db:
            where = (GraphEntity.external_ref == ref, GraphEntity.source_id == self.sources[source])
            row = await db.scalar(
                select(GraphEntity).where(*where, GraphEntity.deleted_at.is_(None))
            )
        assert row is not None, ref
        return row

    async def arm_nodes(self, source: int = 0) -> list[GraphEntity]:
        """The arm assembly's root, BasePlate, Peg[0] and Peg[1]."""
        return [await self.node(ref, source) for ref in (*_TTA_ARM, _TTA_PEG1)]

    async def sync(self, source: int = 0, edits: Sequence[tuple[str, str]] = ()) -> None:
        """A fixture sync (an edited export at a new microversion for a re-sync), through the
        app's own registry and integration cache; its transport calls are kept apart."""
        if edits:
            self.fake.step = _tta_edited(edits)
            self.fake.bump_microversion(f"9{len(self.synced):011d}")
        start = len(self.router.calls)
        done = await worker.execute_source_sync(
            sessionmaker=self.maker, registry=self.app.state.connector_registry,
            secret_store=self.secrets, source_id=self.sources[source],
            store=InMemoryCacheStore(), enqueue_jobs=None,
            trigger=SyncTrigger.WEBHOOK if edits else SyncTrigger.MANUAL,  # a doorbell: ask
        )  # fmt: skip
        assert done is not None
        self.synced.append(len(self.router.calls) - start)

    async def add_source(self, connection: uuid.UUID | None = None) -> None:
        secret = f"source/p811/{len(self.sources)}"
        async with self.maker() as db:
            source = Source(
                project_id=self.project, team_id=self.team, type=SourceType.ONSHAPE,
                name="arm cad", status=SourceStatus.CONNECTED, config={"documents": ["dA"]},
                secret_ref=secret, account_external_id=_TTA_ACCOUNT, connection_id=connection,
            )  # fmt: skip
            db.add(source)
            await db.commit()
        for ref in (secret, refresh_secret_ref(secret)):
            await self.secrets.put(ref, "fixture-not-a-token")
        self.sources.append(source.id)
        await self.sync(len(self.sources) - 1)

    async def meshes(self, nodes: Sequence[GraphEntity]) -> dict[str, Any]:
        """Alice asks for the nodes' meshes (one element); this process's runner prepares it."""
        before, self.ready = len(self.prepared), asyncio.Event()
        asked = _tta_data(
            await self.post("alice", "twin", "meshes", body={"cad_node_ids": _tta_ids(nodes)}), 202
        )
        while len(self.prepared) <= before:
            await asyncio.wait_for(self.ready.wait(), _TTA_WAIT_S)
        return asked

    async def ledger(self) -> dict[str, Any] | None:
        """The connector's year ledger in Redis, when Redis is up (none in these settings)."""
        redis = getattr(self.app.state, "redis", None)
        if redis is None:
            return None
        keys = sorted(await redis.keys("solus:intq:*:acct:*:20[0-9][0-9]"))
        return {key: await redis.get(key) for key in keys}


@pytest.fixture
async def tta(
    app: FastAPI,
    client: AsyncClient,
    engine: AsyncEngine,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[_Tta]:
    """Alice's project (the fake arm, one CAD source synced from the fixtures), Bob a member of
    her team, Carol in a team of her own, Dave a viewer; the whole test inside the transport."""
    maker: Maker = async_sessionmaker(engine, expire_on_commit=False)
    carol, dave = (bearer(user["sub"], user["email"]) for user in (_TTA_CAROL, _TTA_DAVE))
    alice = uuid.UUID((await me(client, alice_headers))["id"])
    team = await create_team(client, alice_headers)
    project = uuid.UUID((await create_project(client, alice_headers, team["id"]))["id"])
    for headers, user, role in ((bob_headers, BOB, "member"), (dave, _TTA_DAVE, "viewer")):
        await me(client, headers)
        await add_member(client, alice_headers, headers, user, team["id"], role=role)
    await me(client, carol)
    other = await create_project(client, carol, (await create_team(client, carol, name="B"))["id"])
    async with maker() as db:
        await db.execute(update(User).values(data_collection_consent=True))
        arm = await seed_fake_arm(db, project, user_id=None)
        connection = AccountConnection(
            user_id=alice, provider=SourceType.ONSHAPE, status=ConnectionStatus.CONNECTED,
            account_external_id=_TTA_ACCOUNT,
        )  # fmt: skip
        db.add(connection)
        await db.commit()
    who = {"alice": alice_headers, "bob": bob_headers, "carol": carol, "dave": dave, "none": {}}
    fake = _TtaOnshape(poll_depth=0)
    monkeypatch.setattr(app.state.bench_runs, "on_stopped", lambda *_args: None)  # no write-up
    app.state.settings.bench_replay_root = FIXTURES
    async with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        router.route().mock(side_effect=fake)
        bench = _Tta(
            app, client, maker, router, fake, InMemorySecretStore(), project,
            uuid.UUID(team["id"]), alice, arm, who, uuid.UUID(other["id"]),
        )  # fmt: skip
        _tta_watch_jobs(bench, monkeypatch)
        await bench.add_source(connection.id)
        try:
            yield bench
        finally:
            await twin_meshes.close_process_runner()
            await app.state.bench_sessions.aclose_all()
            await app.state.bench_runs.aclose()
    assert fake.unhandled == []


def _tta_watch_jobs(bench: _Tta, monkeypatch: pytest.MonkeyPatch) -> None:
    real = twin_meshes.prepare_mesh

    async def watched(deps: twin_meshes.MeshJobDeps, row_id: uuid.UUID | str) -> None:
        await real(deps, row_id)
        bench.prepared.append(uuid.UUID(str(row_id)))
        bench.ready.set()

    monkeypatch.setattr(twin_meshes, "prepare_mesh", watched)


def _tta_edited(edits: Sequence[tuple[str, str]]) -> str:
    step = STEP_EXPORT
    for old, new in edits:
        assert step.count(old) == 1, old
        step = step.replace(old, new)
    return step


@contextmanager
def _tta_sealed(bench: _Tta, seal: _TtaSeal) -> Iterator[None]:
    """A stretch that may reach no connector: every outbound path refused or counted."""

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        seal.reached.append("connector client or token request")
        raise AssertionError("a connector was reached")

    def build(*args: Any, **_kwargs: Any) -> Any:
        seal.builds.append(args[:1])
        raise AssertionError("a scoped connector was built")

    async def enqueue(*args: Any, **_kwargs: Any) -> None:
        seal.syncs.append(args[:1])

    start = len(bench.router.calls)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(OnshapeConnector, "http", staticmethod(refuse))
        patch.setattr(OnshapeConnector, "_token_request", refuse)
        patch.setattr(bench.app.state.connector_registry, "create_scoped", build)
        patch.setattr(sources_router, "enqueue_sync", enqueue)
        try:
            yield
        finally:
            seal.calls += len(bench.router.calls) - start


async def _tta_link(bench: _Tta, part: uuid.UUID, cad: GraphEntity) -> None:
    """The edge `hardware.link_part` writes (scenario 2 drives the card itself)."""
    async with bench.maker() as db:
        await write_edge(
            db, project_id=bench.project, src_id=part, dst_id=cad.id,
            relation_type=RELATION_SAME_AS, origin="manual", confidence=1.0,
            evidence=[EdgeEvidence(kind=EvidenceKind.USER_CONFIRMED, ref=str(bench.alice_id))],
            created_by=bench.alice_id,
        )  # fmt: skip
        await db.commit()


async def _tta_hidden_part(bench: _Tta, cad: GraphEntity) -> uuid.UUID:
    """A part Alice onboarded and keeps out of the graph, linked to `cad`."""
    async with bench.maker() as db:
        part = GraphEntity(
            project_id=bench.project, kind=kinds.PART, domain=Domain.ELECTRICAL, origin="manual",
            name=_TTA_HIDDEN, attrs=visibility_attrs(in_graph=False, onboarded_by=bench.alice_id),
        )  # fmt: skip
        db.add(part)
        await db.commit()
    await _tta_link(bench, part.id, cad)
    return part.id


async def _tta_row(bench: _Tta, model: Any, row_id: uuid.UUID) -> Any:
    async with bench.maker() as db:
        return await db.get(model, row_id)


def _tta_ids(rows: Sequence[GraphEntity]) -> list[str]:
    return [str(row.id) for row in rows]


def _tta_data(answer: Response, status: int = 200) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    data: dict[str, Any] = answer.json()["data"]
    return data


def _tta_bodies(twin: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {body["cad_node_id"]: body for body in twin["bodies"]}


def _tta_view(views: dict[str, Any], part: uuid.UUID) -> dict[str, Any]:
    (row,) = [row for row in views["parts"] if row["entity_id"] == str(part)]
    return dict(row)


def _tta_not_found(*answers: Response) -> None:
    for answer in answers:
        assert answer.status_code == 404, answer.text
        assert answer.json()["error"]["code"] == "not_found"


def _tta_unseen(*answers: Response, words: Sequence[str]) -> None:
    for answer in answers:
        assert answer.status_code == 200, answer.text
        assert not [word for word in words if word in answer.text], answer.text


async def _tta_counts(bench: _Tta) -> tuple[int, int, int]:
    """(findings, model usage debits, same_as edges) of the whole database."""
    async with bench.maker() as db:
        found = select(func.count()).select_from(GraphEntity)
        findings = await db.scalar(found.where(GraphEntity.kind == kinds.FINDING))
        debits = select(func.count()).select_from(CreditLedger)
        usage = await db.scalar(debits.where(CreditLedger.type == CreditTxnType.USAGE))
        same = select(func.count()).select_from(GraphEdge)
        links = await db.scalar(same.where(GraphEdge.relation_type == RELATION_SAME_AS))
    return int(findings or 0), int(usage or 0), int(links or 0)


async def _tta_meshes(bench: _Tta) -> list[tuple[Any, ...]]:
    """Every mesh row with its artifact: what neither a read nor a revocation may change."""
    async with bench.maker() as db:
        rows = await db.execute(
            select(CadTwinMesh.id, CadTwinMesh.status, CadTwinMesh.updated_at, Artifact.id)
            .outerjoin(Artifact, Artifact.id == CadTwinMesh.artifact_id)
            .order_by(CadTwinMesh.id)
        )
    return [tuple(row) for row in rows]


def _tta_report(number: int, name: str, seal: _TtaSeal, bench: _Tta, seen: str) -> None:
    seal.assert_none()
    syncs = "+".join(str(n) for n in bench.synced)
    _TTA_REPORT.append(
        f"{number} {name}: {seal.calls} connector calls outside the fixture syncs ({syncs}), "
        f"{len(seal.builds)} scoped builds, {len(seal.syncs)} sync enqueues, model 0; {seen}"
    )


async def _tta_session(tta: _Tta) -> str:
    """A replay session of the fake arm (the dev replay provider), its transport held quiet."""
    with pytest.MonkeyPatch.context() as patch:
        _gate_the_transport(patch, _Gate())
        started = await tta.post("alice", "sessions", body=_replay_body(tta.arm.robot, RECORDING))
    return str(_tta_data(started, 201)["id"])


async def _tta_recorded(tta: _Tta, roots: list[str], parts: list[str]) -> str:
    """A session, Record, the twin pinned while the run runs, stop, the session ended; the part
    views read while it runs."""
    session = await _tta_session(tta)
    _tta_data(await tta.get("alice", "part-views"))
    body = {"session_ids": [session], "name": "Twin run"}
    run = _tta_data(await tta.post("alice", "runs", body=body), 201)
    pin = {"roots": roots, "parts": parts}
    put = await tta.client.put(
        tta.url("runs", run["id"], "twin"), json=pin, headers=tta.headers["alice"]
    )
    assert _tta_data(put)["pinned"] is True
    _tta_data(await tta.post("alice", "runs", run["id"], "stop"))
    _tta_data(await tta.post("alice", "sessions", session, "stop"))
    return str(run["id"])


# ----------------------------------------------------------------- 1. zero connector calls


@_TTA_REQUIRES_OCCT
async def test_1_a_bench_session_with_a_twin_makes_zero_connector_calls(tta: _Tta) -> None:
    root, plate, peg0, peg1 = await tta.arm_nodes()
    servo = tta.arm.parts[0]
    await _tta_link(tta, servo, plate)
    hidden = await _tta_hidden_part(tta, peg1)
    parts, seal, ledger = [str(servo), str(hidden)], _TtaSeal(), await tta.ledger()

    with _tta_sealed(tta, seal):
        shown = _tta_data(await tta.get("alice", "twin", root=str(root.id)))
        added = _tta_data(await tta.get("alice", "twin", root=str(root.id), part=parts))
        asked = await tta.meshes([plate, peg0, peg1])
        twin = _tta_data(await tta.get("alice", "twin", root=str(root.id), part=parts))
        mesh_id = _tta_bodies(twin)[str(plate.id)]["mesh"]["mesh_id"]
        live = await tta.get("alice", "twin", "meshes", mesh_id, node=str(plate.id))
        views = _tta_data(await tta.get("alice", "part-views"))
        run_id = await _tta_recorded(tta, [str(root.id)], parts)
        pinned = _tta_data(await tta.get("alice", "runs", run_id, "twin"))
        kept = await tta.get("alice", "twin", "meshes", mesh_id, node=str(plate.id), run=run_id)
        his = await tta.get("bob", "runs", run_id, "twin")
        _tta_unseen(
            await tta.get("bob", "twin", root=str(root.id), part=parts),
            his,
            await tta.get("bob", "part-views"),
            words=(parts[1], _TTA_HIDDEN),
        )
        _tta_not_found(
            await tta.get("carol", "twin", root=str(root.id)),
            await tta.get("carol", "runs", run_id, "twin"),
            await tta.get("carol", "twin", "meshes", mesh_id, node=str(plate.id), run=run_id),
        )

    assert await tta.ledger() == ledger
    assert [b["name"] for b in shown["bodies"]] == ["BasePlate", "Peg", "Peg"]
    assert {b["reason"] for b in shown["bodies"]} == {"no_stored_geometry"}
    assert _tta_bodies(added)[str(plate.id)]["linked_part_id"] == str(servo)
    assert asked == {"queued": 1, "ready": 0, "refused": 0}
    assert {b["mesh"]["status"] for b in twin["bodies"]} == {"ready"}
    assert (live.status_code, live.headers["cache-control"]) == (200, "private, no-store")
    assert (kept.status_code, kept.content) == (200, live.content)
    assert _tta_view(views, servo)["cad_link"]["state"] == "live"
    assert pinned["pinned"] is True and _tta_bodies(pinned)[str(plate.id)]["mesh"] is not None
    assert _tta_bodies(his.json()["data"])[str(plate.id)]["linked_part_id"] == str(servo)
    assert await _tta_counts(tta) == (0, 0, 2)
    seen = f"ledger {ledger}; Bob: the arm's run, never the hidden part; Carol: 404"
    _tta_report(1, "zero connector calls", seal, tta, seen)


# ------------------------------------------------- 2. a link broken by a sync is flagged


async def _tta_edge(bench: _Tta, src: uuid.UUID, dst: uuid.UUID) -> dict[str, Any]:
    """Every column of the `same_as` row."""
    async with bench.maker() as db:
        where = (GraphEdge.src_id == src, GraphEdge.dst_id == dst)
        edge = await db.scalar(select(GraphEdge).where(*where))
    assert edge is not None
    return {column.key: getattr(edge, column.key) for column in GraphEdge.__table__.columns}


def _tta_broken(link: dict[str, Any], node: GraphEntity) -> None:
    named = (link["state"], link["reason"], link["cad_node_id"], link["name"])
    assert named == ("broken", "removed_from_cad", str(node.id), "BasePlate")
    assert datetime.fromisoformat(link["broken_at"]) == node.deleted_at


@_TTA_REQUIRES_OCCT
async def test_2_a_link_that_broke_after_a_sync_is_flagged_not_dropped(
    tta: _Tta, engine: AsyncEngine
) -> None:
    plate, servo, seal = (await tta.arm_nodes())[1], tta.arm.parts[0], _TtaSeal()
    cards = _cards(engine, tta.project, tta.alice_id)
    args = {"part_id": str(servo), "targets": [{"entity_id": str(plate.id)}]}
    parked = await _park(engine, cards, str(tta.team), tta.project, tta.alice_id, LINK_PART, args)
    linked = _ran(await _approve(engine, cards, parked, tta.project, tta.alice_id))
    edge, counts = await _tta_edge(tta, servo, plate.id), await _tta_counts(tta)

    await tta.sync(edits=_TTA_RENAMED)

    with _tta_sealed(tta, seal):
        hers = _tta_data(await tta.get("alice", "part-views"))
        his = _tta_data(await tta.get("bob", "part-views"))
        twin = _tta_data(await tta.get("alice", "twin", part=[str(servo)]))
        _tta_not_found(
            await tta.get("carol", "part-views"), await tta.get("carol", "twin", part=[str(servo)])
        )

    assert [row["entity_id"] for row in linked["linked"]] == [str(plate.id)]
    assert await _tta_edge(tta, servo, plate.id) == edge
    gone = await _tta_row(tta, GraphEntity, plate.id)
    assert gone.deleted_at is not None
    for views in (hers, his):
        _tta_broken(_tta_view(views, servo)["cad_link"], gone)
    (link,) = twin["links"]
    _tta_broken(link, gone)
    assert await _tta_counts(tta) == counts
    seen = "Alice and Bob read broken 'BasePlate', the edge unchanged, no finding; Carol: 404"
    _tta_report(2, "a broken link is flagged", seal, tta, seen)


# ----------------------------------------------------------- 3. states the server decides


@_TTA_REQUIRES_OCCT
async def test_3_linked_design_only_and_hidden_are_decided_by_the_server(tta: _Tta) -> None:
    root, plate, peg0, peg1 = await tta.arm_nodes()
    servo, seal = tta.arm.parts[0], _TtaSeal()
    await _tta_link(tta, servo, plate)
    hidden = await _tta_hidden_part(tta, peg1)
    parts = [str(servo), str(hidden)]

    with _tta_sealed(tta, seal):
        hers = _tta_data(await tta.get("alice", "twin", root=str(root.id), part=parts))
        his = await tta.get("bob", "twin", root=str(root.id), part=parts)
        sent = await tta.get("bob", "twin", part=[str(hidden)])
        _tta_not_found(await tta.get("carol", "twin", root=str(root.id), part=parts))

    ids = _tta_ids([plate, peg0, peg1])
    linked = [_tta_bodies(hers)[node]["linked_part_id"] for node in ids]
    assert linked == [str(servo), None, str(hidden)]
    shown = [_tta_bodies(his.json()["data"])[node]["linked_part_id"] for node in ids]
    assert shown == [str(servo), None, None]
    _tta_unseen(his, sent, words=(str(hidden), _TTA_HIDDEN))
    assert (sent.json()["data"]["roots"], sent.json()["data"]["bodies"]) == ([], [])
    seen = "Alice: linked, none, hidden; Bob: linked, none, none; Carol: 404"
    _tta_report(3, "states the server decides", seal, tta, seen)


# ------------------------------------------------------- 4. a recorded run keeps its version


def _tta_drawn(twin: dict[str, Any]) -> list[tuple[str, list[float]]]:
    return [(body["name"], body["matrix"]) for body in twin["bodies"]]


@_TTA_REQUIRES_OCCT
async def test_4_a_recorded_run_keeps_the_version_it_ran_against(tta: _Tta) -> None:
    root, plate, peg0, peg1 = await tta.arm_nodes()
    servo, seal = tta.arm.parts[1], _TtaSeal()
    await _tta_link(tta, servo, peg0)
    with _tta_sealed(tta, seal):
        await tta.meshes([plate, peg0, peg1])
        run_id = await _tta_recorded(tta, [str(root.id)], [str(servo)])
        then = _tta_data(await tta.get("alice", "runs", run_id, "twin"))

    await tta.sync(edits=_TTA_RENAMED + _TTA_MOVED)

    mesh_id, node = _tta_bodies(then)[str(peg0.id)]["mesh"]["mesh_id"], str(peg0.id)
    with _tta_sealed(tta, seal):
        live = _tta_data(await tta.get("alice", "twin", root=str(root.id)))
        now = _tta_data(await tta.get("alice", "runs", run_id, "twin"))
        his = _tta_data(await tta.get("bob", "runs", run_id, "twin"))
        old = await tta.get("alice", "twin", "meshes", mesh_id, node=node, run=run_id)
        _tta_not_found(
            await tta.get("alice", "twin", "meshes", mesh_id, node=node),
            await tta.get("carol", "runs", run_id, "twin"),
            await tta.get("carol", "twin", "meshes", mesh_id, node=node, run=run_id),
        )

    assert _tta_drawn(now) == _tta_drawn(his) == _tta_drawn(then)
    assert [name for name, _ in _tta_drawn(then)] == ["BasePlate", "Peg", "Peg"]
    assert [name for name, _ in _tta_drawn(live)] == ["Deck", "Peg", "Peg"]
    moved = (_tta_bodies(then)[node]["matrix"][7], _tta_bodies(live)[node]["matrix"][7])
    assert moved == (pytest.approx(0.008), pytest.approx(0.030))
    assert old.status_code == 200 and _tta_bodies(his)[node]["linked_part_id"] == str(servo)
    seen = "the pin draws 'BasePlate' at y 0.008 m, the live twin 'Deck' and 0.030 m; Carol: 404"
    _tta_report(4, "a recorded run keeps its version", seal, tta, seen)


# ------------------------------------------------------------------------------ 5. revoked


@_TTA_REQUIRES_OCCT
async def test_5_a_revoked_connection_keeps_the_meshes_and_breaks_no_link(tta: _Tta) -> None:
    root, plate, peg0, peg1 = await tta.arm_nodes()
    other_root, other_plate = [await tta.node(ref.replace(":e1:", ":e2:")) for ref in _TTA_ARM[:2]]
    servo, seal = tta.arm.parts[0], _TtaSeal()
    await _tta_link(tta, servo, plate)
    with _tta_sealed(tta, seal):
        await tta.meshes([plate, peg0, peg1])
    meshes = await _tta_meshes(tta)
    async with tta.maker() as db:
        mine = select(AccountConnection).where(AccountConnection.user_id == tta.alice_id)
        connection = await db.scalar(mine)
        assert connection is not None
        assert await revoke_connection(db, tta.secrets, connection) == 1
        await db.commit()

    with _tta_sealed(tta, seal):
        twin = _tta_data(await tta.get("alice", "twin", root=str(root.id)))
        his = _tta_data(await tta.get("bob", "twin", root=str(root.id)))
        body = {"cad_node_ids": [str(other_plate.id)]}
        asked = _tta_data(await tta.post("alice", "twin", "meshes", body=body), 202)
        unmade = _tta_data(await tta.get("alice", "twin", root=str(other_root.id)))
        views = _tta_data(await tta.get("alice", "part-views"))
        _tta_not_found(await tta.get("carol", "twin", root=str(root.id)))

    for answer in (twin, his):
        assert {b["mesh"]["status"] for b in answer["bodies"]} == {"ready"}
    assert asked == {"queued": 0, "ready": 0, "refused": 1}
    assert {b["reason"] for b in unmade["bodies"]} == {"connection_revoked"}
    assert await _tta_meshes(tta) == meshes
    assert _tta_view(views, servo)["cad_link"]["state"] == "live"
    seen = "Alice and Bob draw the kept meshes, a new request is refused, the link live; Carol: 404"
    _tta_report(5, "revoked", seal, tta, seen)


# ------------------------------------------------------------ 6. teammate and another team


@_TTA_REQUIRES_OCCT
async def test_6_a_teammate_and_another_team_end_to_end(tta: _Tta) -> None:
    root, plate, peg0, peg1 = await tta.arm_nodes()
    hidden, seal = await _tta_hidden_part(tta, peg0), _TtaSeal()
    with _tta_sealed(tta, seal):
        await tta.meshes([plate, peg0, peg1])
    async with tta.maker() as db:  # Peg[1] is Alice's alone from here on
        row = await db.get(GraphEntity, peg1.id)
        assert row is not None
        row.attrs = {**row.attrs, **visibility_attrs(in_graph=False, onboarded_by=tta.alice_id)}
        await db.commit()
    mesh = str((await _tta_meshes(tta))[0][0])
    reads = [
        ("twin", {"root": str(root.id), "part": str(hidden)}),
        ("twin/meshes/" + mesh, {"node": str(plate.id)}),
        ("cad-nodes", {"q": ""}),
    ]

    with _tta_sealed(tta, seal):
        for path, params in reads:
            assert (await tta.get("none", path, **params)).status_code == 401
            assert (await tta.get("dave", path, **params)).status_code == 403
            _tta_not_found(await tta.get("carol", path, **params))
            own = tta.url(path, project=tta.carol_project)
            theirs = await tta.client.get(own, params=params, headers=tta.headers["carol"])
            assert theirs.status_code in (200, 404) and str(plate.id) not in theirs.text
        body = {"cad_node_ids": [str(plate.id)]}
        posts = [await tta.post(who, "twin", "meshes", body=body) for who in ("none", "dave")]
        _tta_not_found(await tta.post("carol", "twin", "meshes", body=body))
        twin = await tta.get("bob", "twin", root=str(root.id), part=str(hidden))
        rows = await tta.get("bob", "cad-nodes", q="Peg")
        _tta_not_found(await tta.get("bob", "twin/meshes/" + mesh, node=str(peg1.id)))
        mine = await tta.get("alice", "twin/meshes/" + mesh, node=str(peg1.id))

    assert [post.status_code for post in posts] == [401, 403]
    _tta_unseen(twin, rows, words=(str(hidden), _TTA_HIDDEN, str(peg1.id)))
    assert _tta_bodies(twin.json()["data"])[str(peg0.id)]["linked_part_id"] is None
    assert mine.status_code == 200
    seen = "no token 401, a viewer 403, Carol 404 and nothing of A's; Bob: design only, no Peg[1]"
    _tta_report(6, "a teammate and another team", seal, tta, seen)


# --------------------------------------------------- 7. gone with the source and the project


async def _tta_drain() -> None:
    await asyncio.wait_for(twin_mesh_purge._tmp_drain(), _TTA_WAIT_S)


@_TTA_REQUIRES_OCCT
async def test_7_meshes_go_with_their_source_and_project_bytes_included(
    tta: _Tta, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, seal = _TtaStore(), _TtaSeal()
    monkeypatch.setattr(tta.app.state, "artifact_store", store)
    twin_mesh_purge.bind_twin_mesh_store(store)
    try:
        for _ in range(2):
            await tta.add_source()
        with _tta_sealed(tta, seal):
            for index in range(3):
                await tta.meshes((await tta.arm_nodes(index))[1:])
        made = [str(row[3]) for row in await _tta_meshes(tta)]
        by_source = [await _tta_artifact_of(tta, source) for source in tta.sources]
        with _tta_sealed(tta, seal):
            deleted = await _tta_disconnects(tta, store)
            async with tta.maker() as db:  # a deletion rolled back deletes no byte
                assert await twin_mesh_purge.queue_twin_mesh_purge(db, project_ids=[tta.project])
                await db.rollback()
            await _tta_drain()
            deleted.append(list(store.deleted))
            url = f"/api/v1/projects/{tta.project}?confirm=true"
            gone = await tta.client.delete(url, headers=tta.headers["alice"])
            assert gone.status_code == 204, gone.text
            await _tta_drain()
    finally:
        twin_mesh_purge.bind_twin_mesh_store(None)

    assert sorted(made) == sorted(by_source) and len(set(made)) == 3
    assert deleted == [[], by_source[:1], by_source[:2], by_source[:2]]
    assert store.deleted == by_source and store.blobs == {}
    assert await _tta_meshes(tta) == []
    assert [await _tta_row(tta, Artifact, uuid.UUID(made_id)) for made_id in made] == [None] * 3
    seen = (
        "Carol's delete 404; each source took its own bytes, the project the rest; none on rollback"
    )
    _tta_report(7, "gone with the source and the project", seal, tta, seen)


async def _tta_artifact_of(tta: _Tta, source: uuid.UUID) -> str:
    async with tta.maker() as db:
        row = await db.scalar(select(CadTwinMesh).where(CadTwinMesh.source_id == source))
    assert row is not None and row.status == "ready", row
    return str(row.artifact_id)


async def _tta_disconnects(tta: _Tta, store: _TtaStore) -> list[list[str]]:
    """Carol's disconnect of A's source (404), then Alice's: with and without its entities."""
    url = f"/api/v1/projects/{tta.project}/sources/"
    refused = await tta.client.delete(url + str(tta.sources[0]), headers=tta.headers["carol"])
    _tta_not_found(refused)
    seen = [list(store.deleted)]
    for source, retain in zip(tta.sources[:2], ("true", "false"), strict=True):
        answer = await tta.client.delete(
            url + str(source), params={"retain_entities": retain}, headers=tta.headers["alice"]
        )
        assert answer.status_code == 200, answer.text
        await _tta_drain()
        seen.append(list(store.deleted))
    return seen
