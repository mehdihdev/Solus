"""SOLUSDEV-330 P8-29: the Sync section read (spec 1.22; docs/api/workspace.md "Sync per node").

The service is shared code: it reaches a connector only through duck-typed hooks, so these tests
use the recorded CAD fixture connector and a code host with no hooks. The counter is proven
against the fixture upstream's meter and a fake counter store, never the real service.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Final
from unittest.mock import Mock

import httpx
import pytest
import respx
from conftest import FakeGitHub, requires_occt
from fastapi import BackgroundTasks, Response
from fixtures.onshape_fake import FakeOnshape, Meter
from solus_api.connectors import worker
from solus_api.connectors.contracts import Domain, EntityOut, SyncResult
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.registry import ConnectorRegistry, _onshape_meter
from solus_api.connectors.runtime import apply_sync_result, refresh_secret_ref
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.core.config import Settings
from solus_api.core.errors import APIError
from solus_api.deps import ProjectContext
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.linking.linker import RELATION_SAME_AS
from solus_api.models import (
    AccountConnection,
    CadTwinMesh,
    ConnectionStatus,
    GraphEntity,
    JobStatus,
    Project,
    Role,
    Source,
    SourceStatus,
    SourceSyncUnit,
    SourceType,
    Sync,
    Team,
    User,
)
from solus_api.routers import sources
from solus_api.services.node_sync import node_sync_service
from solus_api.services.node_sync.node_sync_service import (
    NodeSyncSectionOut,
    node_sync_subject,
    sync_section,
)
from solus_contracts.relations import EdgeEvidence, EvidenceKind
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_connector_quota import FakeRedis

_TNSS_CAD_ROWS: Final = (
    ("dA:document", "cad_document", "Arm document", {"document_id": "dA"}),
    ("dA:e1:p1", "part", "bracket", {"document_id": "dA", "element_id": "e1"}),
    ("dA:e1:p3", "part", "plate", {"document_id": "dA", "element_id": "e1"}),
    ("dB:document", "cad_document", "Base document", {"document_id": "dB"}),
    ("dB:e2:p2", "part", "base", {"document_id": "dB", "element_id": "e2"}),
)
_TNSS_VENDORS: Final = ("onshape", "github", "gitlab", "kicad", "altium")
_TNSS_KIND_WORDS: Final = ("partstudio", "part studio", "elementtype")  # matched lowercased
_TNSS_OCCT: pytest.MarkDecorator = requires_occt  # typed: the conftest mark is untyped


@dataclass(frozen=True)
class _TnssWorld:
    project: Project
    team: Team
    owner: User
    mate: User
    cad: Source
    git: Source
    nodes: dict[str, uuid.UUID]
    part: uuid.UUID
    broken_part: uuid.UUID


def _tnss_entity(key: str, kind: str, name: str, props: dict[str, Any]) -> EntityOut:
    attrs = {**props, "is_assembly": False} if kind == "part" else props
    return EntityOut(
        source_key=key, type=kind, domain=Domain.MECHANICAL, name=name, properties=attrs
    )


def _tnss_registry(settings: Settings | None = None, redis: object | None = None) -> Any:
    """The CAD fixture connector (metered when a counter store is given) and a code host with
    no unit or cost hook."""
    registry = ConnectorRegistry()
    registry.register(
        "onshape", lambda: OnshapeConnector(client_id="c", client_secret="s", poll_interval=0.0)
    )
    registry.register("github", FakeGitHub)
    if settings is not None:
        registry.register_scoped(
            "onshape",
            lambda ctx: OnshapeConnector(
                client_id="c", client_secret="s", poll_interval=0.0,
                meter=_onshape_meter(settings, redis, ctx),
            ),
        )  # fmt: skip
    return registry


async def _tnss_people(db: AsyncSession) -> tuple[Team, Project, User, User]:
    team = Team(name="T")
    owner = User(supabase_user_id=f"sb-{uuid.uuid4()}", email="o@x.test", display_name="Ada  Owner")
    mate = User(supabase_user_id=f"sb-{uuid.uuid4()}", email="m@x.test")
    db.add_all([team, owner, mate])
    await db.flush()
    project = Project(team_id=team.id, name="P")
    db.add(project)
    await db.flush()
    return team, project, owner, mate


async def _tnss_sources(
    db: AsyncSession, project: Project, owner: User, *, legacy: bool
) -> tuple[Source, Source]:
    connection = AccountConnection(
        user_id=owner.id, provider=SourceType.ONSHAPE, status=ConnectionStatus.CONNECTED
    )
    db.add(connection)
    await db.flush()
    connection.secret_ref = f"connection/{connection.id}/onshape"
    cad = Source(
        project_id=project.id, team_id=project.team_id, type=SourceType.ONSHAPE, name="cad",
        status=SourceStatus.CONNECTED, secret_ref=connection.secret_ref,
        connection_id=None if legacy else connection.id, account_external_id="acct-a",
        config={"documents": ["dA", "dB"]},
    )  # fmt: skip
    git = Source(
        project_id=project.id, team_id=project.team_id, type=SourceType.GITHUB, name="firmware",
        status=SourceStatus.CONNECTED, secret_ref=f"source/{uuid.uuid4()}/x",
        config={"repo": "o/r"}, cursor={"sha": "deadbeef0123456789"},
    )  # fmt: skip
    db.add_all([cad, git])
    await db.flush()
    rows = [_tnss_entity(*row) for row in _TNSS_CAD_ROWS]
    await apply_sync_result(db, cad, SyncResult(entities=rows))
    code = [
        EntityOut(source_key=":repo", type="code_repo", domain=Domain.CODE, name="o/r"),
        EntityOut(source_key="src/main.py", type="code_file", domain=Domain.CODE, name="main.py"),
    ]
    await apply_sync_result(db, git, SyncResult(entities=code))
    return cad, git


async def _tnss_part(db: AsyncSession, project: Project, name: str, **attrs: Any) -> uuid.UUID:
    part = GraphEntity(
        project_id=project.id, kind="part", domain=Domain.ELECTRICAL, origin="manual",
        name=name, attrs=attrs,
    )  # fmt: skip
    db.add(part)
    await db.flush()
    return part.id


async def _tnss_link(
    db: AsyncSession, project: Project, by: User, part: uuid.UUID, cad: Any
) -> None:
    await write_edge(
        db, project_id=project.id, src_id=part, dst_id=cad, relation_type=RELATION_SAME_AS,
        origin="manual", confidence=1.0, created_by=by.id,
        evidence=[EdgeEvidence(kind=EvidenceKind.USER_CONFIRMED, ref=str(by.id))],
    )  # fmt: skip


async def _tnss_nodes(db: AsyncSession, *sources_: Source) -> dict[str, uuid.UUID]:
    from sqlalchemy import select

    rows = await db.execute(
        select(GraphEntity.external_ref, GraphEntity.id).where(
            GraphEntity.source_id.in_([s.id for s in sources_])
        )
    )
    return {str(ref): entity_id for ref, entity_id in rows.tuples()}


async def _tnss_build(db: AsyncSession, *, legacy: bool = False) -> _TnssWorld:
    """A metered CAD source tracking dA and dB, bound to the owner's account connection (none
    when `legacy`), a code host source, and three parts linked to dA: one live, one hidden from
    everyone but the owner, and one whose CAD end a later sync removed (broken)."""
    team, project, owner, mate = await _tnss_people(db)
    cad, git = await _tnss_sources(db, project, owner, legacy=legacy)
    nodes = await _tnss_nodes(db, cad, git)
    part = await _tnss_part(db, project, "elbow servo")
    hidden = await _tnss_part(
        db, project, "secret servo", **visibility_attrs(in_graph=False, onboarded_by=owner.id)
    )
    broken = await _tnss_part(db, project, "wrist servo")
    for linked, end in ((part, "dA:e1:p1"), (hidden, "dA:e1:p1"), (broken, "dA:e1:p3")):
        await _tnss_link(db, project, owner, linked, nodes[end])
    kept = [_tnss_entity(*row) for row in _TNSS_CAD_ROWS if row[0] != "dA:e1:p3"]
    await apply_sync_result(db, cad, SyncResult(entities=kept))
    await db.commit()
    return _TnssWorld(project, team, owner, mate, cad, git, nodes, part, broken)


@pytest.fixture
async def _tnss_world(engine: AsyncEngine) -> AsyncIterator[_TnssWorld]:
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        yield await _tnss_build(db)


@pytest.fixture
def _tnss_no_calls() -> Iterator[respx.Router]:
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=httpx.Response(500))
        yield router
    assert len(router.calls) == 0, f"a read made {len(router.calls)} call(s)"


def _tnss_ctx(world: _TnssWorld, user: User, role: Role = Role.MEMBER) -> ProjectContext:
    membership: Any = SimpleNamespace(role=role)
    return ProjectContext(project=world.project, team=world.team, membership=membership, user=user)


async def _tnss_section(
    db: AsyncSession,
    world: _TnssWorld,
    ref: str,
    *,
    user: User | None = None,
    role: Role = Role.MEMBER,
    redis: object | None = None,
    settings: Settings | None = None,
) -> NodeSyncSectionOut:
    reader = user or world.owner
    ctx = _tnss_ctx(world, reader, role)
    registry = _tnss_registry()
    with bind_scope(GraphReadScope(world.project.id, viewer_id=reader.id)):
        subject = await node_sync_subject(db, ctx, world.nodes[ref], registry=registry)
        return await sync_section(
            db, ctx, subject, settings=settings or _tnss_settings(), redis=redis, registry=registry
        )  # fmt: skip


def _tnss_settings() -> Settings:
    return Settings(_env_file=None, supabase_jwt_secret="x" * 40)  # type: ignore[call-arg]


# ------------------------------------------------------------------ the unit and the source


async def test_a_cad_node_reads_its_document_unit_label_cost_and_provider(
    db: AsyncSession, _tnss_world: _TnssWorld, _tnss_no_calls: respx.Router
) -> None:
    section = await _tnss_section(db, _tnss_world, "dA:e1:p1")
    assert (section.unit.key, section.unit.scope, section.unit.label) == (
        "dA", "document", "Arm document",
    )  # fmt: skip
    assert section.source_id == _tnss_world.cad.id and section.source_name == "cad"
    assert section.provider_label == "Onshape"
    assert section.cost is not None and section.cost.estimate > 0
    assert (section.sync_policy, section.policy_default) == ("tell_me", True)
    assert section.commit is None and section.synced_at is None and section.checked is False
    assert (section.can_spend, section.spend_refusal, section.owner_name) == (True, None, None)


async def test_a_git_file_node_is_the_whole_source_with_no_cost_and_its_commit(
    db: AsyncSession, _tnss_world: _TnssWorld, _tnss_no_calls: respx.Router
) -> None:
    section = await _tnss_section(db, _tnss_world, "src/main.py")
    assert (section.unit.key, section.unit.scope, section.unit.label) == ("", "source", "firmware")
    assert (section.cost, section.provider_label) == (None, None)
    assert section.commit == "deadbeef0123"
    assert (section.sync_policy, section.policy_default) == ("automatic", True)
    assert section.used_by.twin is False and section.used_by.parts == []


async def _tnss_sync_row(db: AsyncSession, source: Source, unit: str | None, **fields: Any) -> None:
    db.add(
        Sync(
            source_id=source.id, project_id=source.project_id, status=JobStatus.SUCCEEDED,
            unit_key=unit, **fields,
        )
    )  # fmt: skip
    await db.commit()


async def test_checked_follows_the_units_last_succeeded_sync(
    db: AsyncSession, _tnss_world: _TnssWorld
) -> None:
    now = datetime.now(UTC)
    cad = _tnss_world.cad
    await _tnss_sync_row(db, cad, "dA", unchanged=True, finished_at=now - timedelta(minutes=2))
    await _tnss_sync_row(db, cad, "dB", unchanged=False, finished_at=now)
    skipped = await _tnss_section(db, _tnss_world, "dA:e1:p1")
    assert skipped.checked is True and skipped.synced_at == now - timedelta(minutes=2)
    await _tnss_sync_row(db, cad, "dA", unchanged=False, finished_at=now - timedelta(minutes=1))
    wrote = await _tnss_section(db, _tnss_world, "dA:e1:p1")
    assert wrote.checked is False and wrote.synced_at == now - timedelta(minutes=1)
    await _tnss_sync_row(db, cad, None, unchanged=True, finished_at=now + timedelta(minutes=1))
    assert (await _tnss_section(db, _tnss_world, "dA:e1:p1")).checked is True  # a whole sync


# ------------------------------------------------------------------ the notice and Used by


async def test_source_changed_counts_the_used_by_parts_in_the_unit(
    db: AsyncSession, _tnss_world: _TnssWorld
) -> None:
    cad = _tnss_world.cad
    assert (await _tnss_section(db, _tnss_world, "dA:e1:p1")).source_changed is None
    at = datetime.now(UTC)
    db.add(
        SourceSyncUnit(
            project_id=cad.project_id, team_id=cad.team_id, source_id=cad.id, unit_key="dA",
            changed_at=at, changed_via="webhook", changed_verified=True,
        )
    )  # fmt: skip
    await db.commit()
    changed = (
        await _tnss_section(db, _tnss_world, "dA:document", user=_tnss_world.mate)
    ).source_changed
    assert changed is not None
    assert (changed.at, changed.via, changed.verified, changed.parts) == (at, "webhook", True, 2)
    other = await _tnss_section(db, _tnss_world, "dB:e2:p2")
    assert other.source_changed is None


async def test_used_by_lists_the_twin_and_every_visible_linked_part_broken_included(
    db: AsyncSession, _tnss_world: _TnssWorld
) -> None:
    mate = await _tnss_section(db, _tnss_world, "dA:e1:p1", user=_tnss_world.mate)
    assert mate.used_by.twin is False
    assert [(p.id, p.name, p.link) for p in mate.used_by.parts] == [
        (_tnss_world.part, "elbow servo", "live"),
        (_tnss_world.broken_part, "wrist servo", "broken"),
    ]
    assert mate.used_by.more == 0
    owner = await _tnss_section(db, _tnss_world, "dA:e1:p1")
    assert [p.name for p in owner.used_by.parts] == ["elbow servo", "secret servo", "wrist servo"]
    cad = _tnss_world.cad
    db.add(
        CadTwinMesh(
            project_id=cad.project_id, team_id=cad.team_id, source_id=cad.id, document_key="dA",
            element_key="e1", export_revision="r1", export_fingerprint="f1", keys=[],
            status="ready",
        )
    )  # fmt: skip
    await db.commit()
    assert (await _tnss_section(db, _tnss_world, "dA:e1:p1")).used_by.twin is True
    assert (await _tnss_section(db, _tnss_world, "dB:e2:p2")).used_by.twin is False


# ------------------------------------------------------------------ the spend words (A12)


async def test_the_spend_refusal_says_why_a_person_may_not_spend(
    db: AsyncSession, _tnss_world: _TnssWorld
) -> None:
    mate = await _tnss_section(db, _tnss_world, "dA:e1:p1", user=_tnss_world.mate)
    assert (mate.can_spend, mate.spend_refusal, mate.owner_name) == (
        False,
        "not_owner",
        "Ada Owner",
    )
    viewer = await _tnss_section(db, _tnss_world, "src/main.py", role=Role.VIEWER)
    assert (viewer.can_spend, viewer.spend_refusal, viewer.owner_name) == (False, "role", None)
    cad = await db.get(Source, _tnss_world.cad.id)
    assert cad is not None
    cad.status, cad.secret_ref = SourceStatus.DISCONNECTED, None
    await db.commit()
    revoked = await _tnss_section(db, _tnss_world, "dA:e1:p1")
    assert (revoked.can_spend, revoked.spend_refusal) == (False, "not_connected")


async def test_a_legacy_grant_reads_older_connection_for_everyone(engine: AsyncEngine) -> None:
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        world = await _tnss_build(db, legacy=True)
        section = await _tnss_section(db, world, "dA:e1:p1", role=Role.OWNER)
    assert (section.can_spend, section.spend_refusal, section.owner_name) == (
        False, "older_connection", None,
    )  # fmt: skip


async def test_a_revision_view_node_reads_its_bases_unit_and_cannot_spend(
    db: AsyncSession, _tnss_world: _TnssWorld
) -> None:
    git = _tnss_world.git
    snapshot = Source(
        project_id=git.project_id, team_id=git.team_id, type=SourceType.GITHUB, name="firmware@x",
        status=SourceStatus.CONNECTED, revision_base_source_id=git.id, cursor={"sha": "abc1234"},
    )  # fmt: skip
    db.add(snapshot)
    await db.flush()
    file = EntityOut(source_key="src/main.py", type="code_file", domain=Domain.CODE, name="main.py")
    await apply_sync_result(db, snapshot, SyncResult(entities=[file]))
    await db.commit()
    entity = (await _tnss_nodes(db, snapshot))["src/main.py"]
    ctx = _tnss_ctx(_tnss_world, _tnss_world.owner)
    registry = _tnss_registry()
    scope = GraphReadScope(git.project_id, ((git.id, snapshot.id),), viewer_id=_tnss_world.owner.id)
    with bind_scope(scope):
        subject = await node_sync_subject(db, ctx, entity, registry=registry)
        section = await sync_section(
            db, ctx, subject, settings=_tnss_settings(), redis=None, registry=registry
        )  # fmt: skip
    assert (section.can_spend, section.spend_refusal) == (False, "revision")
    assert section.commit == "abc1234" and section.unit.label == "firmware"


async def test_a_hidden_or_unknown_node_and_one_with_no_source_are_not_found(
    db: AsyncSession, _tnss_world: _TnssWorld
) -> None:
    hidden = await db.get(GraphEntity, _tnss_world.nodes["dB:e2:p2"])
    assert hidden is not None
    hidden.attrs = {
        **hidden.attrs,
        **visibility_attrs(in_graph=False, onboarded_by=_tnss_world.owner.id),
    }
    robot = GraphEntity(
        project_id=_tnss_world.project.id, kind="ros_node", domain=Domain.RUNTIME,
        origin="manual", name="survey",
    )  # fmt: skip
    db.add(robot)
    await db.commit()
    ctx = _tnss_ctx(_tnss_world, _tnss_world.mate)
    with bind_scope(GraphReadScope(_tnss_world.project.id, viewer_id=_tnss_world.mate.id)):
        for entity in (hidden.id, robot.id, uuid.uuid4()):
            with pytest.raises(APIError) as refused:
                await node_sync_subject(db, ctx, entity, registry=_tnss_registry())
            assert (refused.value.status_code, refused.value.code) == (404, "not_found")


# ------------------------------------------------------------------ the cost and the counter


async def test_with_no_counter_store_the_cost_is_not_counted_and_the_estimate_stays(
    db: AsyncSession, _tnss_world: _TnssWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    cost = (await _tnss_section(db, _tnss_world, "dA:e1:p1")).cost
    assert cost is not None
    assert (cost.counted, cost.used, cost.allowance, cost.band) == (False, None, None, "ok")
    assert cost.estimate >= OnshapeConnector(client_id="c", client_secret="s").estimate_sync_calls(
        "dA", ["ASSEMBLY"]
    )
    assert cost.notices_free is False
    monkeypatch.setattr(OnshapeConnector, "notices_are_free", lambda _self, _source: True)
    after = (await _tnss_section(db, _tnss_world, "dA:e1:p1")).cost
    assert after is not None and after.notices_free is True


@pytest.fixture
async def _tnss_onshape() -> AsyncIterator[tuple[FakeOnshape, Meter]]:
    fake = FakeOnshape(poll_depth=0)
    async with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=fake)
        yield fake, Meter(router)
    assert fake.unhandled == []


@_TNSS_OCCT
async def test_used_moves_by_exactly_the_calls_a_node_sync_spent(
    engine: AsyncEngine,
    settings: Settings,
    _tnss_onshape: tuple[FakeOnshape, Meter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, meter = _tnss_onshape
    monkeypatch.setattr(sources, "record_activity", Mock())
    monkeypatch.setattr(sources, "emit_event", Mock())
    monkeypatch.setattr(worker, "_ambient_callback_base", lambda _provider: None)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    redis = FakeRedis()
    async with maker() as db:
        world = await _tnss_build(db)
        before = await _tnss_section(db, world, "dA:e1:p1", redis=redis, settings=settings)
    assert before.cost is not None and (before.cost.counted, before.cost.used) == (True, 0)
    secrets = InMemorySecretStore()
    assert world.cad.secret_ref is not None
    await secrets.put(world.cad.secret_ref, "tok")
    await secrets.put(refresh_secret_ref(world.cad.secret_ref), "rt")
    state = SimpleNamespace(
        sessionmaker=maker, connector_registry=_tnss_registry(settings, redis), secret_store=secrets
    )
    meter.reset()
    async with maker() as db:
        row = await db.get(Source, world.cad.id)
        assert row is not None
        request: Any = SimpleNamespace(app=SimpleNamespace(state=state))
        inline: Any = SimpleNamespace(sync_inline=True, redis_url=None)
        await sources.enqueue_sync(
            db, _tnss_ctx(world, world.owner), row, request, BackgroundTasks(), inline, Response(),
            unit_key="dA",
        )  # fmt: skip
    spent = meter.counted
    assert spent > 0
    async with maker() as db:
        after = await _tnss_section(db, world, "dA:document", redis=redis, settings=settings)
    assert after.cost is not None and after.cost.used == spent


# ------------------------------------------------------------------ shared code


def test_the_service_names_no_connector_and_imports_none() -> None:
    text = inspect.getsource(node_sync_service).lower()
    assert [word for word in _TNSS_VENDORS if word in text] == []
    assert "solus_api.connectors." not in text.replace("solus_api.connectors.registry", "")
    package = Path(inspect.getfile(node_sync_service)).parent
    named = [
        (path.name, word)
        for path in sorted(package.glob("*.py"))
        for word in _TNSS_KIND_WORDS
        if word in path.read_text(encoding="utf-8").lower()
    ]
    assert named == []  # A20 (b): a connector's element kinds stay in that connector


async def test_the_service_asks_the_hook_with_one_empty_kind_word_per_element(
    db: AsyncSession, _tnss_world: _TnssWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A20 (b): the graph stores no element kind, so the service passes "" per element of the
    document and the connector decides what an unknown kind costs; its answer is the cost."""
    second = GraphEntity(
        project_id=_tnss_world.project.id, source_id=_tnss_world.cad.id, kind="part",
        domain=Domain.MECHANICAL, origin="connector", name="wrist", external_ref="dA:e7:p9",
        attrs={"document_id": "dA", "element_id": "e7", "is_assembly": False},
    )  # fmt: skip
    db.add(second)
    await db.commit()
    asked: list[tuple[str, list[Any]]] = []

    def stub(_self: object, unit_key: str, element_kinds: Any) -> int:
        asked.append((unit_key, list(element_kinds)))
        return 4242

    monkeypatch.setattr(OnshapeConnector, "estimate_sync_calls", stub)
    cost = (await _tnss_section(db, _tnss_world, "dA:e1:p1")).cost
    assert asked == [("dA", ["", ""])]
    assert cost is not None and cost.estimate == 4242
