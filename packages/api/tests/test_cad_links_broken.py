"""SOLUSDEV-330 P8-05: a link that broke after a sync is flagged, not dropped
(docs/api/bench-sessions.md section 13, `cad_link`; spec 1.10).

A body gone from the CAD (its row tombstoned by the runtime's stale sweep) reads `broken`,
`removed_from_cad`, with the time it went and the name it last had; a fingerprint link the
linker retracted with its CAD end tombstoned reads `link_retracted`. A revoked connection breaks
no link. A disconnect, with or without `retain_entities`, leaves no CAD node behind, so no link.
The read writes nothing: no edge, no finding.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from conftest import create_project, create_team, me
from fixtures.session_clocks import fixed_arrival_clock
from httpx import AsyncClient
from solus_api.connectors.contracts import EntityOut, SyncResult
from solus_api.connectors.runtime import apply_sync_result
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.fingerprint.contract import FingerprintOutput
from solus_api.graph import kinds
from solus_api.graph.buffer import InMemoryTelemetryBuffer
from solus_api.graph.edges import write_edge
from solus_api.graph.read_scope import visibility_attrs
from solus_api.graph.resolver import DictEntityResolver
from solus_api.graph.telemetry import TelemetryPlumbing
from solus_api.linking.linker import LINK_ORIGIN, RELATION_SAME_AS, link
from solus_api.livebench.bench_part_view_types import PartViewsOut
from solus_api.livebench.bench_part_views import part_views
from solus_api.livebench.bench_subject_types import BenchDeps
from solus_api.livebench.sessions import SessionManager
from solus_api.livebench.twin.twin_types import CadLinkOut
from solus_api.models import (
    AccountConnection,
    ConnectionStatus,
    Domain,
    GraphEdge,
    GraphEntity,
    Project,
    Source,
    SourceStatus,
    SourceType,
    Team,
    User,
)
from solus_api.services.connections import revoke_connection
from solus_contracts.relations import EdgeEvidence, EvidenceKind
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_sessions import T0

_TCLB_BOB = uuid.uuid4()
_TCLB_BODIES = ("elbow bracket", "wrist plate")


@dataclass(frozen=True)
class _TclbWorld:
    project: uuid.UUID
    owner: uuid.UUID
    source: uuid.UUID
    part: uuid.UUID
    bodies: dict[str, uuid.UUID]


def _tclb_result(*names: str) -> SyncResult:
    """A fixture sync of the CAD source: one mechanical part per name."""
    return SyncResult(
        entities=[
            EntityOut(
                source_key=f"body/{name}",
                type=kinds.PART,
                domain=Domain.MECHANICAL,
                name=name,
                properties={"is_assembly": False},
            )
            for name in names
        ]
    )


async def _tclb_bodies(db: AsyncSession, source: uuid.UUID) -> dict[str, uuid.UUID]:
    rows = await db.scalars(select(GraphEntity).where(GraphEntity.source_id == source))
    return {row.name: row.id for row in rows}


async def _tclb_seed(
    db: AsyncSession, team: uuid.UUID, project: uuid.UUID, owner: uuid.UUID, **attrs: Any
) -> _TclbWorld:
    """The CAD source, bound to the owner's account connection, synced with two bodies, and
    one hardware part."""
    connection = AccountConnection(
        user_id=owner,
        provider=SourceType.ONSHAPE,
        status=ConnectionStatus.CONNECTED,
        account_external_id=f"acct-{uuid.uuid4().hex[:8]}",
    )
    db.add(connection)
    await db.flush()
    source = Source(
        project_id=project,
        team_id=team,
        type=SourceType.ONSHAPE,
        name="rover cad",
        status=SourceStatus.CONNECTED,
        connection_id=connection.id,
    )
    db.add(source)
    await db.flush()
    await apply_sync_result(db, source, _tclb_result(*_TCLB_BODIES))
    part = GraphEntity(
        project_id=project,
        kind=kinds.PART,
        domain=Domain.ELECTRICAL,
        origin="manual",
        name="elbow servo",
        attrs=attrs,
    )
    db.add(part)
    await db.flush()
    bodies = await _tclb_bodies(db, source.id)
    return _TclbWorld(project, owner, source.id, part.id, bodies)


async def _tclb_world(db: AsyncSession, **attrs: Any) -> _TclbWorld:
    owner = User(supabase_user_id=f"sub-{uuid.uuid4().hex[:8]}", email="owner@example.com")
    team = Team(name="broken links")
    db.add_all([owner, team])
    await db.flush()
    project = Project(team_id=team.id, name="broken links", created_by=owner.id)
    db.add(project)
    await db.flush()
    return await _tclb_seed(db, team.id, project.id, owner.id, **attrs)


async def _tclb_http_world(
    db: AsyncSession, client: AsyncClient, headers: dict[str, str]
) -> _TclbWorld:
    """The same world in a project made through the API, for the disconnect route."""
    user = await me(client, headers)
    team = await create_team(client, headers)
    project = await create_project(client, headers, team["id"])
    world = await _tclb_seed(
        db, uuid.UUID(team["id"]), uuid.UUID(project["id"]), uuid.UUID(user["id"])
    )
    await db.commit()
    return world


async def _tclb_manual(db: AsyncSession, world: _TclbWorld, cad: uuid.UUID) -> None:
    """The edge `hardware.link_part` writes."""
    await write_edge(
        db,
        project_id=world.project,
        src_id=world.part,
        dst_id=cad,
        relation_type=RELATION_SAME_AS,
        origin="manual",
        confidence=1.0,
        evidence=[EdgeEvidence(kind=EvidenceKind.USER_CONFIRMED, ref=str(world.owner))],
        created_by=world.owner,
    )


async def _tclb_fingerprint(db: AsyncSession, world: _TclbWorld, cad: uuid.UUID) -> None:
    db.add(
        GraphEdge(
            project_id=world.project,
            src_id=cad,
            dst_id=world.part,
            relation_type=RELATION_SAME_AS,
            domain_pair="electrical<->mechanical",
            origin=LINK_ORIGIN,
            confidence=0.9,
            attrs={"matched": True, "canonical_id": str(uuid.uuid4())},
        )
    )
    await db.flush()


async def _tclb_resync_without(db: AsyncSession, world: _TclbWorld, gone: str) -> None:
    source = await db.get(Source, world.source)
    assert source is not None
    await apply_sync_result(db, source, _tclb_result(*(n for n in _TCLB_BODIES if n != gone)))


async def _tclb_views(
    db: AsyncSession, world: _TclbWorld, viewer: uuid.UUID | None = None
) -> PartViewsOut:
    plumbing = TelemetryPlumbing(InMemoryTelemetryBuffer(), DictEntityResolver({}))
    manager = SessionManager(plumbing, clock=fixed_arrival_clock(T0))
    deps = BenchDeps(
        local=None, settings=None, manager=manager, captures=None, artifacts=None, hub=None
    )
    return await part_views(db, deps, world.project, viewer or world.owner)


async def _tclb_link_of(
    db: AsyncSession, world: _TclbWorld, viewer: uuid.UUID | None = None
) -> CadLinkOut | None:
    (row,) = [
        row for row in (await _tclb_views(db, world, viewer)).parts if row.entity_id == world.part
    ]
    return row.cad_link


def _tclb_edge_state(edge: GraphEdge) -> tuple[Any, ...]:
    return (edge.src_id, edge.dst_id, edge.origin, edge.confidence, edge.deleted_at, edge.attrs)


async def _tclb_counts(db: AsyncSession, project: uuid.UUID) -> tuple[int, int]:
    edges = await db.scalar(
        select(func.count()).select_from(GraphEdge).where(GraphEdge.project_id == project)
    )
    findings = await db.scalar(
        select(func.count())
        .select_from(GraphEntity)
        .where(GraphEntity.project_id == project, GraphEntity.kind == kinds.FINDING)
    )
    return int(edges or 0), int(findings or 0)


# ------------------------------------------------------------------------------ broken


async def test_a_body_gone_from_the_cad_reads_broken_and_its_edge_is_unchanged(
    db: AsyncSession,
) -> None:
    world = await _tclb_world(db)
    elbow = world.bodies["elbow bracket"]
    await _tclb_manual(db, world, elbow)
    assert await _tclb_link_of(db, world) == CadLinkOut(
        state="live", cad_node_id=elbow, name="elbow bracket"
    )
    edge = await db.scalar(select(GraphEdge).where(GraphEdge.dst_id == elbow))
    assert edge is not None
    before = _tclb_edge_state(edge)

    await _tclb_resync_without(db, world, "elbow bracket")

    node = await db.get(GraphEntity, elbow, populate_existing=True)
    assert node is not None and node.deleted_at is not None
    await db.refresh(edge)
    assert _tclb_edge_state(edge) == before
    assert await _tclb_link_of(db, world) == CadLinkOut(
        state="broken",
        cad_node_id=elbow,
        name="elbow bracket",
        reason="removed_from_cad",
        broken_at=node.deleted_at,
    )
    (row,) = [r for r in (await _tclb_views(db, world)).parts if r.entity_id == world.part]
    assert row.cad_node_id is None


async def test_a_fingerprint_link_retracted_with_its_cad_end_tombstoned_reads_link_retracted(
    db: AsyncSession,
) -> None:
    world = await _tclb_world(db)
    elbow = world.bodies["elbow bracket"]
    await _tclb_fingerprint(db, world, elbow)
    await _tclb_resync_without(db, world, "elbow bracket")
    await link(
        db,
        FingerprintOutput(canonical_parts=[], unmatched=[], ambiguous=[]),
        project_id=world.project,
    )
    edge = await db.scalar(select(GraphEdge).where(GraphEdge.src_id == elbow))
    assert edge is not None and edge.deleted_at is not None

    node = await db.get(GraphEntity, elbow)
    assert node is not None and node.deleted_at is not None
    assert await _tclb_link_of(db, world) == CadLinkOut(
        state="broken",
        cad_node_id=elbow,
        name="elbow bracket",
        reason="link_retracted",
        broken_at=node.deleted_at,
    )


async def test_a_retracted_link_whose_cad_node_is_still_live_is_no_link(
    db: AsyncSession,
) -> None:
    """The linker changed its mind about a body that is still there: nothing broke."""
    world = await _tclb_world(db)
    await _tclb_fingerprint(db, world, world.bodies["elbow bracket"])
    await link(
        db,
        FingerprintOutput(canonical_parts=[], unmatched=[], ambiguous=[]),
        project_id=world.project,
    )

    assert await _tclb_link_of(db, world) is None


async def test_a_live_link_wins_over_a_broken_one_and_two_broken_are_none(
    db: AsyncSession,
) -> None:
    world = await _tclb_world(db)
    await _tclb_manual(db, world, world.bodies["elbow bracket"])
    await _tclb_manual(db, world, world.bodies["wrist plate"])
    await _tclb_resync_without(db, world, "elbow bracket")

    wrist = world.bodies["wrist plate"]
    assert await _tclb_link_of(db, world) == CadLinkOut(
        state="live", cad_node_id=wrist, name="wrist plate"
    )

    source = await db.get(Source, world.source)
    assert source is not None
    await apply_sync_result(db, source, SyncResult())
    assert await _tclb_link_of(db, world) is None


async def test_reading_writes_no_edge_and_raises_no_finding(db: AsyncSession) -> None:
    world = await _tclb_world(db)
    await _tclb_manual(db, world, world.bodies["elbow bracket"])
    await _tclb_resync_without(db, world, "elbow bracket")
    before = await _tclb_counts(db, world.project)

    assert (await _tclb_link_of(db, world)) is not None
    await _tclb_link_of(db, world, _TCLB_BOB)

    assert await _tclb_counts(db, world.project) == before
    assert not db.new and not db.dirty


# ------------------------------------------------------------------------------ connections


async def test_a_revoked_connection_leaves_the_link_live(db: AsyncSession) -> None:
    world = await _tclb_world(db)
    elbow = world.bodies["elbow bracket"]
    await _tclb_manual(db, world, elbow)
    connection = await db.scalar(
        select(AccountConnection).where(AccountConnection.user_id == world.owner)
    )
    assert connection is not None

    assert await revoke_connection(db, InMemorySecretStore(), connection) == 1

    source = await db.get(Source, world.source)
    assert source is not None and source.status is SourceStatus.DISCONNECTED
    assert await _tclb_link_of(db, world) == CadLinkOut(
        state="live", cad_node_id=elbow, name="elbow bracket"
    )


async def test_a_disconnect_that_retains_entities_leaves_no_link(
    db: AsyncSession, client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    world = await _tclb_http_world(db, client, alice_headers)
    elbow = world.bodies["elbow bracket"]
    await _tclb_manual(db, world, elbow)
    await db.commit()
    assert await _tclb_link_of(db, world) is not None

    resp = await client.delete(
        f"/api/v1/projects/{world.project}/sources/{world.source}?retain_entities=true",
        headers=alice_headers,
    )
    assert resp.status_code == 200, resp.text
    db.expire_all()

    node = await db.get(GraphEntity, elbow)
    assert node is not None and node.origin == "manual" and node.source_id is None
    assert await db.get(Source, world.source) is None
    assert await _tclb_link_of(db, world) is None


async def test_a_disconnect_that_deletes_the_rows_leaves_no_link(
    db: AsyncSession, client: AsyncClient, alice_headers: dict[str, str]
) -> None:
    world = await _tclb_http_world(db, client, alice_headers)
    elbow = world.bodies["elbow bracket"]
    await _tclb_manual(db, world, elbow)
    await db.commit()

    resp = await client.delete(
        f"/api/v1/projects/{world.project}/sources/{world.source}", headers=alice_headers
    )
    assert resp.status_code == 200, resp.text
    db.expire_all()

    assert await db.get(GraphEntity, elbow) is None
    assert await _tclb_link_of(db, world) is None


# ------------------------------------------------------------------------------ who sees what


async def test_a_teammate_who_cannot_see_the_part_gets_no_row(db: AsyncSession) -> None:
    world = await _tclb_world(db)
    part = await db.get(GraphEntity, world.part)
    assert part is not None
    part.attrs = visibility_attrs(in_graph=False, onboarded_by=world.owner)
    await _tclb_manual(db, world, world.bodies["elbow bracket"])
    await _tclb_resync_without(db, world, "elbow bracket")

    assert await _tclb_link_of(db, world) is not None
    theirs = await _tclb_views(db, world, _TCLB_BOB)
    assert world.part not in {row.entity_id for row in theirs.parts}


async def test_a_teammate_who_cannot_see_the_node_gets_no_cad_link(db: AsyncSession) -> None:
    world = await _tclb_world(db)
    elbow = world.bodies["elbow bracket"]
    node = await db.get(GraphEntity, elbow)
    assert node is not None
    node.attrs = {**node.attrs, **visibility_attrs(in_graph=False, onboarded_by=world.owner)}
    await _tclb_manual(db, world, elbow)

    assert await _tclb_link_of(db, world) is not None
    assert await _tclb_link_of(db, world, _TCLB_BOB) is None

    await _tclb_resync_without(db, world, "elbow bracket")

    assert (await _tclb_link_of(db, world)) == CadLinkOut(
        state="broken",
        cad_node_id=elbow,
        name="elbow bracket",
        reason="removed_from_cad",
        broken_at=node.deleted_at,
    )
    assert await _tclb_link_of(db, world, _TCLB_BOB) is None
