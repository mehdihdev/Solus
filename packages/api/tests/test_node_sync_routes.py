"""SOLUSDEV-330 P8-29: the sync routes (spec 1.22; docs/api/workspace.md "The routes").

Every read makes zero connector calls (a respx catch-all on every host); a node sync is queued
through the one enqueue (`routers/sources.enqueue_sync`) and its dispatch is recorded, never run.
The world built here is shared by the access and spend-path tests.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, Final
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from conftest import BOB, add_member, create_project, create_team, me
from httpx import AsyncClient
from solus_api.connectors.contracts import Domain, EntityOut, SyncResult
from solus_api.connectors.onshape import OnshapeConnector
from solus_api.connectors.runtime import apply_sync_result
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import visibility_attrs
from solus_api.linking.linker import RELATION_SAME_AS
from solus_api.models import (
    AccountConnection,
    ConnectionStatus,
    GraphEntity,
    Job,
    Source,
    SourceStatus,
    SourceSyncUnit,
    SourceType,
    utcnow,
)
from solus_api.routers import sources
from solus_api.services.node_sync import node_sync_routes, node_sync_service
from solus_api.services.node_sync.sync_units import clear_mark
from solus_contracts.relations import EdgeEvidence, EvidenceKind
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

_TNSR_CAD_ROWS: Final = (
    ("dA:document", "cad_document", "Arm document", {"document_id": "dA"}),
    ("dA:e1:p1", "part", "bracket", {"document_id": "dA", "element_id": "e1"}),
    ("dB:document", "cad_document", "Base document", {"document_id": "dB"}),
    ("dB:e2:p2", "part", "base", {"document_id": "dB", "element_id": "e2"}),
)
_TNSR_SECTION_KEYS: Final = {
    "entity_id", "source_id", "source_name", "provider_label", "unit", "synced_at", "checked",
    "commit", "source_changed", "sync_policy", "policy_default", "cost", "can_spend",
    "owner_name", "spend_refusal", "used_by", "review_id",
}  # fmt: skip


@dataclass(frozen=True)
class _TnsrWorld:
    base: str  # /api/v1/projects/{project}
    project: uuid.UUID
    team: str
    alice: uuid.UUID
    bob: uuid.UUID
    cad: uuid.UUID
    git: uuid.UUID
    nodes: dict[str, uuid.UUID]
    part: uuid.UUID


def _tnsr_entity(key: str, kind: str, name: str, props: dict[str, Any]) -> EntityOut:
    attrs = {**props, "is_assembly": False} if kind == "part" else props
    return EntityOut(
        source_key=key, type=kind, domain=Domain.MECHANICAL, name=name, properties=attrs
    )


async def _tnsr_sources(
    db: AsyncSession, project: uuid.UUID, team: uuid.UUID, owner: uuid.UUID, legacy: bool
) -> tuple[Source, Source]:
    connection = AccountConnection(
        user_id=owner, provider=SourceType.ONSHAPE, status=ConnectionStatus.CONNECTED
    )
    db.add(connection)
    await db.flush()
    connection.secret_ref = f"connection/{connection.id}/onshape"
    cad = Source(
        project_id=project, team_id=team, type=SourceType.ONSHAPE, name="cad",
        status=SourceStatus.CONNECTED, secret_ref=connection.secret_ref,
        connection_id=None if legacy else connection.id, config={"documents": ["dA", "dB"]},
    )  # fmt: skip
    git = Source(
        project_id=project, team_id=team, type=SourceType.GITHUB, name="firmware",
        status=SourceStatus.CONNECTED, secret_ref=f"source/{uuid.uuid4()}/x",
        config={"repo": "o/r"}, cursor={"sha": "deadbeef"},
    )  # fmt: skip
    db.add_all([cad, git])
    await db.flush()
    await apply_sync_result(
        db, cad, SyncResult(entities=[_tnsr_entity(*r) for r in _TNSR_CAD_ROWS])
    )
    code = [
        EntityOut(source_key=":repo", type="code_repo", domain=Domain.CODE, name="o/r"),
        EntityOut(source_key="src/main.py", type="code_file", domain=Domain.CODE, name="main.py"),
    ]
    await apply_sync_result(db, git, SyncResult(entities=code))
    return cad, git


async def _tnsr_parts(
    db: AsyncSession, project: uuid.UUID, owner: uuid.UUID, cad_node: uuid.UUID
) -> uuid.UUID:
    """A visible part and one hidden from everyone but its onboarder, both linked to `cad_node`."""
    hidden_attrs = visibility_attrs(in_graph=False, onboarded_by=owner)
    ids = []
    for name, attrs in (("elbow servo", {}), ("secret servo", hidden_attrs)):
        part = GraphEntity(
            project_id=project, kind="part", domain=Domain.ELECTRICAL, origin="manual",
            name=name, attrs=attrs,
        )  # fmt: skip
        db.add(part)
        await db.flush()
        await write_edge(
            db, project_id=project, src_id=part.id, dst_id=cad_node,
            relation_type=RELATION_SAME_AS, origin="manual", confidence=1.0, created_by=owner,
            evidence=[EdgeEvidence(kind=EvidenceKind.USER_CONFIRMED, ref=str(owner))],
        )  # fmt: skip
        ids.append(part.id)
    return ids[0]


async def _tnsr_world(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    *,
    legacy: bool = False,
) -> _TnsrWorld:
    """Alice's team and project with Bob as a member; a CAD source tracking dA and dB bound to
    Alice's account connection (none when `legacy`), a code host source, two parts linked to
    dA's part (one hidden from Bob), and dB's part hidden from Bob."""
    alice, bob = await me(client, alice_headers), await me(client, bob_headers)
    team = await create_team(client, alice_headers)
    project = await create_project(client, alice_headers, team["id"])
    await add_member(client, alice_headers, bob_headers, BOB, team["id"])
    pid, owner = uuid.UUID(project["id"]), uuid.UUID(alice["id"])
    cad, git = await _tnsr_sources(db, pid, uuid.UUID(team["id"]), owner, legacy)
    rows = await db.execute(
        select(GraphEntity.external_ref, GraphEntity.id).where(
            GraphEntity.source_id.in_([cad.id, git.id])
        )
    )
    nodes = {str(ref): entity_id for ref, entity_id in rows.tuples()}
    part = await _tnsr_parts(db, pid, owner, nodes["dA:e1:p1"])
    hidden = await db.get(GraphEntity, nodes["dB:e2:p2"])
    assert hidden is not None
    hidden.attrs = {**hidden.attrs, **visibility_attrs(in_graph=False, onboarded_by=owner)}
    await db.commit()
    return _TnsrWorld(
        f"/api/v1/projects/{pid}", pid, team["id"], owner, uuid.UUID(bob["id"]),
        cad.id, git.id, nodes, part,
    )  # fmt: skip


@pytest.fixture
def _tnsr_no_calls() -> Iterator[respx.Router]:
    """A catch-all on every host: a route that reached a connector would be counted here."""
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(return_value=httpx.Response(500))
        yield router
    assert len(router.calls) == 0, f"a route made {len(router.calls)} call(s)"


@pytest.fixture
def _tnsr_dispatch(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """The enqueue's dispatch, recorded and never run (no sync, no call)."""
    dispatch = AsyncMock(return_value=None)
    monkeypatch.setattr(sources, "_dispatch_sync", dispatch)
    return dispatch


@pytest.fixture
def _tnsr_events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Every event the node sync service emits: its type and payload."""
    seen: list[tuple[str, dict[str, Any]]] = []

    def record(_session: Any, *, event_type: str, payload: Any = None, **_rest: Any) -> None:
        seen.append((event_type, dict(payload or {})))

    monkeypatch.setattr(node_sync_service, "emit_event", record)
    monkeypatch.setattr(node_sync_routes, "emit_event", record)
    return seen


async def _tnsr_jobs(db: AsyncSession, project: uuid.UUID) -> int:
    return int(
        await db.scalar(select(func.count()).select_from(Job).where(Job.project_id == project)) or 0
    )


# ------------------------------------------------------------------ the reads


async def test_the_section_answers_its_shape_with_zero_calls(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    response = await client.get(
        f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync", headers=alice_headers
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert set(data) == _TNSR_SECTION_KEYS
    assert data["unit"] == {"key": "dA", "scope": "document", "label": "Arm document"}
    assert (data["provider_label"], data["can_spend"], data["spend_refusal"]) == (
        "Onshape",
        True,
        None,
    )
    assert set(data["cost"]) == {"estimate", "used", "allowance", "band", "notices_free", "counted"}
    assert [part["name"] for part in data["used_by"]["parts"]] == ["elbow servo", "secret servo"]
    git = await client.get(
        f"{world.base}/entities/{world.nodes['src/main.py']}/sync", headers=bob_headers
    )
    assert git.status_code == 200, git.text
    assert (git.json()["data"]["unit"]["key"], git.json()["data"]["cost"]) == ("", None)


async def _tnsr_mark(db: AsyncSession, source_id: uuid.UUID, unit: str, policy: str | None) -> None:
    source = await db.get(Source, source_id)
    assert source is not None
    db.add(
        SourceSyncUnit(
            project_id=source.project_id, team_id=source.team_id, source_id=source.id,
            unit_key=unit, policy=policy, changed_at=func.now(), changed_via="webhook",
        )
    )  # fmt: skip
    await db.commit()


async def test_the_marks_answer_marked_units_and_their_visible_entities_never_nothing(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    await _tnsr_mark(db, world.cad, "dA", None)
    await _tnsr_mark(db, world.cad, "dB", "nothing")
    await _tnsr_mark(db, world.git, "", None)
    response = await client.get(f"{world.base}/sources/sync-marks", headers=bob_headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert sorted((u["source_id"], u["unit_key"], u["policy"]) for u in data["units"]) == sorted(
        [(str(world.cad), "dA", "tell_me"), (str(world.git), "", "automatic")]
    )
    wanted = {world.nodes[ref] for ref in ("dA:document", "dA:e1:p1", ":repo", "src/main.py")}
    assert {uuid.UUID(e) for e in data["entity_ids"]} == wanted
    assert data["more"] is False


async def _tnsr_badges(client: AsyncClient, world: _TnsrWorld, headers: dict[str, str]) -> set[Any]:
    response = await client.get(f"{world.base}/sources/sync-marks", headers=headers)
    assert response.status_code == 200, response.text
    return {uuid.UUID(entity) for entity in response.json()["data"]["entity_ids"]}


async def _tnsr_changed(
    client: AsyncClient, world: _TnsrWorld, ref: str, headers: dict[str, str]
) -> Any:
    response = await client.get(f"{world.base}/entities/{world.nodes[ref]}/sync", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["data"]["source_changed"]


async def _tnsr_node_sync(db: AsyncSession, source_id: uuid.UUID, unit: str) -> None:
    """What a succeeded node sync of `unit` that started a second from now clears."""
    await clear_mark(db, source_id, unit, before=utcnow() + timedelta(seconds=1))
    await db.commit()


async def test_a_whole_source_mark_badges_and_reports_only_the_units_it_covers(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
) -> None:
    """A23 (d): the sweep marked "", dA and dB; a node sync of dA clears dA and what covers it,
    in the badge and in dA's Sync section alike; dB keeps both."""
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    for unit in ("", "dA", "dB"):
        await _tnsr_mark(db, world.cad, unit, None)
    await _tnsr_node_sync(db, world.cad, "dA")

    badges = await _tnsr_badges(client, world, alice_headers)

    assert {world.nodes[ref] for ref in ("dB:document", "dB:e2:p2")} <= badges
    assert not {world.nodes[ref] for ref in ("dA:document", "dA:e1:p1")} & badges
    assert await _tnsr_changed(client, world, "dA:e1:p1", alice_headers) is None
    assert (await _tnsr_changed(client, world, "dB:document", alice_headers))["via"] == "webhook"


@pytest.mark.parametrize("swept", [True, False])
async def test_a_whole_source_mark_never_badges_a_do_nothing_unit(
    swept: bool,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
) -> None:
    """dB reads `nothing`. The sweep marked "", dA and dB; a webhook naming no document marked ""
    only. Neither badges dB on the canvas or the twin; dB's panel still shows the chip."""
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    await _tnsr_mark(db, world.cad, "", None)
    if swept:
        await _tnsr_mark(db, world.cad, "dA", None)
        await _tnsr_mark(db, world.cad, "dB", "nothing")
    else:
        source = await db.get(Source, world.cad)
        assert source is not None
        db.add(
            SourceSyncUnit(
                project_id=source.project_id, team_id=source.team_id, source_id=source.id,
                unit_key="dB", policy="nothing",
            )
        )  # fmt: skip
        await db.commit()

    response = await client.get(f"{world.base}/sources/sync-marks", headers=alice_headers)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    badges = {uuid.UUID(entity) for entity in data["entity_ids"]}
    assert {world.nodes[ref] for ref in ("dA:document", "dA:e1:p1")} <= badges
    assert not {world.nodes[ref] for ref in ("dB:document", "dB:e2:p2")} & badges
    assert "dB" not in {unit["unit_key"] for unit in data["units"]}
    assert await _tnsr_changed(client, world, "dB:document", alice_headers) is not None


async def test_a_whole_source_mark_with_no_unit_rows_covers_every_node_until_its_unit_syncs(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    await _tnsr_mark(db, world.cad, "", None)
    cad = {world.nodes[ref] for ref in ("dA:document", "dA:e1:p1", "dB:document", "dB:e2:p2")}
    before = await _tnsr_badges(client, world, alice_headers)
    reported = await _tnsr_changed(client, world, "dA:e1:p1", alice_headers)

    await _tnsr_node_sync(db, world.cad, "dA")

    assert cad <= before
    assert reported is not None and reported["via"] == "webhook"
    after = await _tnsr_badges(client, world, alice_headers)
    assert after & cad == {world.nodes[ref] for ref in ("dB:document", "dB:e2:p2")}
    assert await _tnsr_changed(client, world, "dA:document", alice_headers) is None
    assert await _tnsr_changed(client, world, "dB:document", alice_headers) is not None


# ------------------------------------------------------------------ the policy


async def test_put_sets_each_policy_and_emits_ids_only(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
    _tnsr_events: list[tuple[str, dict[str, Any]]],
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    node = f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync"
    for policy in ("automatic", "nothing", "tell_me"):
        path = f"{world.base}/sources/{world.cad}/sync-units/dA/policy"
        response = await client.put(path, headers=alice_headers, json={"policy": policy})
        assert response.status_code == 200, response.text
        assert response.json()["data"] == {"policy": policy, "policy_default": False}
        section = (await client.get(node, headers=alice_headers)).json()["data"]
        assert (section["sync_policy"], section["policy_default"]) == (policy, False)
    whole = f"{world.base}/sources/{world.git}/sync-units/-/policy"
    assert (
        await client.put(whole, headers=bob_headers, json={"policy": "nothing"})
    ).status_code == 200
    assert _tnsr_events[-1] == (
        "source.sync_policy_set", {"source_id": str(world.git), "policy": "nothing"},
    )  # fmt: skip


@pytest.mark.parametrize(
    ("unit", "body", "status", "code"),
    [
        ("dZ", {"policy": "tell_me"}, 409, "unit_not_tracked"),
        ("a.b", {"policy": "tell_me"}, 422, "validation_error"),
        ("dA", {"policy": "always"}, 422, "validation_error"),
        ("dA", {"policy": "tell_me", "extra": 1}, 422, "validation_error"),
    ],
)
async def test_put_refuses_an_untracked_or_malformed_unit_and_a_bad_body(
    unit: str,
    body: dict[str, Any],
    status: int,
    code: str,
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    path = f"{world.base}/sources/{world.cad}/sync-units/{unit}/policy"
    response = await client.put(path, headers=alice_headers, json=body)
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert await db.scalar(select(func.count()).select_from(SourceSyncUnit)) == 0


# ------------------------------------------------------------------ a node sync


async def test_post_sync_queues_a_unit_or_the_whole_source_and_emits_ids_only(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_no_calls: respx.Router,
    _tnsr_dispatch: AsyncMock,
    _tnsr_events: list[tuple[str, dict[str, Any]]],
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    path = f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync"
    unit = await client.post(path, headers=alice_headers, json={"scope": "unit"})
    assert unit.status_code == 202, unit.text
    assert (unit.json()["data"]["unit_key"], unit.json()["data"]["status"]) == ("dA", "queued")
    assert _tnsr_dispatch.await_args is not None
    assert _tnsr_dispatch.await_args.kwargs["unit_key"] == "dA"
    whole = await client.post(path, headers=alice_headers, json={"scope": "source"})
    assert whole.status_code == 202, whole.text
    assert whole.json()["data"]["unit_key"] == ""
    assert _tnsr_dispatch.await_args.kwargs["unit_key"] is None
    assert await _tnsr_jobs(db, world.project) == 2
    requested = [payload for kind, payload in _tnsr_events if kind == "node.sync_requested"]
    assert requested == [
        {"source_id": str(world.cad), "unit": "dA", "scope": "unit"},
        {"source_id": str(world.cad), "unit": "", "scope": "source"},
    ]


async def test_post_sync_is_409_quota_exhausted_when_the_band_is_exhausted(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    _tnsr_no_calls: respx.Router,
    _tnsr_dispatch: AsyncMock,
    _tnsr_events: list[tuple[str, dict[str, Any]]],
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    spent = SimpleNamespace(used=2500, allowance=2500, status="exhausted")

    async def exhausted(_self: Any, _settings: Any, _redis: Any, _source: Any) -> Any:
        return spent

    monkeypatch.setattr(OnshapeConnector, "quota_state", exhausted)
    path = f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync"
    response = await client.post(path, headers=alice_headers, json={"scope": "unit"})
    assert (response.status_code, response.json()["error"]["code"]) == (409, "quota_exhausted")
    assert await _tnsr_jobs(db, world.project) == 0
    _tnsr_dispatch.assert_not_awaited()
    assert (
        "connector_budget.refused",
        {"source_id": str(world.cad), "reason": "quota_exhausted"},
    ) in _tnsr_events
    section = await client.get(path, headers=alice_headers)
    assert section.json()["data"]["cost"]["band"] == "exhausted"


async def test_post_sync_refuses_a_bad_scope_and_an_unsyncable_source(
    client: AsyncClient,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    db: AsyncSession,
    _tnsr_dispatch: AsyncMock,
) -> None:
    world = await _tnsr_world(client, alice_headers, bob_headers, db)
    path = f"{world.base}/entities/{world.nodes['dA:e1:p1']}/sync"
    bad = await client.post(path, headers=alice_headers, json={"scope": "all"})
    assert bad.status_code == 422
    source = await db.get(Source, world.cad)
    assert source is not None
    source.status = SourceStatus.SYNCING
    await db.commit()
    busy = await client.post(path, headers=alice_headers, json={"scope": "unit"})
    assert (busy.status_code, busy.json()["error"]["code"]) == (409, "sync_in_progress")
    _tnsr_dispatch.assert_not_awaited()


def test_the_routes_name_no_connector() -> None:
    text = inspect.getsource(node_sync_routes).lower()
    assert [w for w in ("onshape", "github", "gitlab", "kicad", "altium") if w in text] == []
