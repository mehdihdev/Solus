"""SOLUSDEV-330 Z1: deleting a project, a team or an account whose hardware has a stored config.

A stored config is a `solus_entries` row whose `configured_entity_id` points at a graph entity
through a RESTRICT key (`fk_solus_config_subject`), so the cascade must delete the project's
entries before its entities. The guard tests fill every table the cascade reaches and read the
database catalog for any key that would block it, so the next project-scoped table is caught.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any, Final

from conftest import create_project, create_team, me
from fastapi import FastAPI
from fixtures.fake_arm import FakeArm, seed_fake_arm
from httpx import AsyncClient
from solus_api.models import (
    Artifact,
    ArtifactStorage,
    BenchRunTwinPin,
    CadTwinMesh,
    Conversation,
    ConversationTurn,
    Domain,
    ErrorSolution,
    Extension,
    ExtensionInstall,
    ExtensionPublisher,
    ExtensionStorage,
    ExtensionVersion,
    GraphEdge,
    GraphEntity,
    HardwareOperation,
    HardwareSuggestion,
    Job,
    JobKind,
    NodeSyncReview,
    OAuthState,
    Project,
    ProjectMembership,
    ProposalOutcome,
    SimSession,
    SimSessionOwner,
    SolusEntry,
    Source,
    SourceRevision,
    SourceSyncUnit,
    SourceType,
    SourceViewSelection,
    SourcingRequest,
    Sync,
    ToolConfirmation,
    TurnRole,
    WidgetLayout,
    WorkspaceLayout,
    utcnow,
)
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

#: Every table with a key into `projects` (the sweep's list): each must be empty for the
#: deleted project afterwards, and each is filled by `_tz1_fill_every_table`.
_TZ1_PROJECT_TABLES: Final = (
    Artifact,
    BenchRunTwinPin,
    CadTwinMesh,
    Conversation,
    ConversationTurn,
    ErrorSolution,
    ExtensionInstall,
    ExtensionStorage,
    GraphEdge,
    GraphEntity,
    HardwareOperation,
    HardwareSuggestion,
    Job,
    NodeSyncReview,
    OAuthState,
    ProjectMembership,
    ProposalOutcome,
    SimSession,
    SolusEntry,
    Source,
    SourceRevision,
    SourceSyncUnit,
    SourceViewSelection,
    SourcingRequest,
    Sync,
    ToolConfirmation,
    WidgetLayout,
    WorkspaceLayout,
)
#: The tables `delete_projects_cascade` deletes by statement; the database's CASCADE reaches
#: the rest. A RESTRICT or NO ACTION key into any table the delete reaches blocks it unless the
#: cascade deletes the referencing rows first, by hand: these are the keys it orders that way.
_TZ1_EXPLICIT: Final = (
    "projects",
    "graph_entity",
    "graph_edge",
    "sources",
    "syncs",
    "jobs",
    "oauth_states",
    "solus_entries",
)
_TZ1_ORDERED_BY_HAND: Final = frozenset({"fk_solus_config_subject"})
_TZ1_FKS: Final = text(
    "SELECT c.conname, c.conrelid::regclass::text AS src, c.confrelid::regclass::text AS dst,"
    " c.confdeltype::text AS rule FROM pg_constraint c WHERE c.contype = 'f'"
)


async def _tz1_project_with_arm(
    client: AsyncClient, app: FastAPI, headers: dict[str, str], team_id: str, name: str
) -> uuid.UUID:
    """A project whose fake arm stores a config per part, plus one source of its own."""
    project_id = uuid.UUID((await create_project(client, headers, team_id, name))["id"])
    async with app.state.sessionmaker() as db:
        await seed_fake_arm(db, project_id, user_id=None)
        db.add(
            Source(
                project_id=project_id,
                team_id=uuid.UUID(team_id),
                type=SourceType.GITHUB,
                name="z1",
            )
        )
        await db.commit()
    return project_id


async def _tz1_counts(app: FastAPI, project_id: uuid.UUID) -> dict[str, int]:
    async with app.state.sessionmaker() as db:
        counts = {
            model.__name__: await db.scalar(
                select(func.count()).select_from(model).where(model.project_id == project_id)
            )
            or 0
            for model in (SolusEntry, GraphEntity, Source)
        }
        counts["Project"] = (
            await db.scalar(
                select(func.count()).select_from(Project).where(Project.id == project_id)
            )
            or 0
        )
    return counts


def _tz1_assert_seeded(counts: dict[str, int]) -> None:
    assert counts["SolusEntry"] > 0 and counts["GraphEntity"] > 0, counts
    assert counts["Source"] == 1 and counts["Project"] == 1, counts


_TZ1_GONE: Final = {"SolusEntry": 0, "GraphEntity": 0, "Source": 0, "Project": 0}


async def test_tz1_project_delete_with_stored_config(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await create_team(client, alice_headers)
    doomed = await _tz1_project_with_arm(client, app, alice_headers, team["id"], "Doomed")
    sibling = await _tz1_project_with_arm(client, app, alice_headers, team["id"], "Sibling")
    elsewhere = await create_team(client, bob_headers, "Elsewhere")
    foreign = await _tz1_project_with_arm(client, app, bob_headers, elsewhere["id"], "Foreign")
    before = {pid: await _tz1_counts(app, pid) for pid in (doomed, sibling, foreign)}
    for counts in before.values():
        _tz1_assert_seeded(counts)

    resp = await client.delete(f"/api/v1/projects/{doomed}?confirm=true", headers=alice_headers)

    assert resp.status_code == 204, resp.text
    assert await _tz1_counts(app, doomed) == _TZ1_GONE
    assert await _tz1_counts(app, sibling) == before[sibling]
    assert await _tz1_counts(app, foreign) == before[foreign]


async def test_tz1_team_delete_with_stored_config(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await create_team(client, alice_headers, "Doomed team")
    doomed = await _tz1_project_with_arm(client, app, alice_headers, team["id"], "Doomed")
    kept_team = await create_team(client, alice_headers, "Kept team")
    kept = await _tz1_project_with_arm(client, app, alice_headers, kept_team["id"], "Kept")
    elsewhere = await create_team(client, bob_headers, "Elsewhere")
    foreign = await _tz1_project_with_arm(client, app, bob_headers, elsewhere["id"], "Foreign")
    before = {pid: await _tz1_counts(app, pid) for pid in (doomed, kept, foreign)}
    for counts in before.values():
        _tz1_assert_seeded(counts)

    resp = await client.delete(f"/api/v1/teams/{team['id']}?confirm=true", headers=alice_headers)

    assert resp.status_code == 204, resp.text
    assert await _tz1_counts(app, doomed) == _TZ1_GONE
    assert await _tz1_counts(app, kept) == before[kept]
    assert await _tz1_counts(app, foreign) == before[foreign]


async def test_tz1_account_delete_with_stored_config(
    client: AsyncClient,
    app: FastAPI,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await create_team(client, alice_headers, "Alice alone")
    doomed = await _tz1_project_with_arm(client, app, alice_headers, team["id"], "Doomed")
    elsewhere = await create_team(client, bob_headers, "Elsewhere")
    foreign = await _tz1_project_with_arm(client, app, bob_headers, elsewhere["id"], "Foreign")
    before = await _tz1_counts(app, foreign)
    _tz1_assert_seeded(await _tz1_counts(app, doomed))
    _tz1_assert_seeded(before)

    resp = await client.delete("/api/v1/users/me", headers=alice_headers)

    assert resp.status_code == 204, resp.text
    assert await _tz1_counts(app, doomed) == _TZ1_GONE
    assert await _tz1_counts(app, foreign) == before


# ------------------------------------------------------------ the guard: every table filled


def _tz1_source_rows(pid: uuid.UUID, tid: uuid.UUID, uid: uuid.UUID, arm: FakeArm) -> list[Any]:
    """Sources and what hangs off them; ids are set here so rows can name each other."""
    base, view = uuid.uuid4(), uuid.uuid4()
    revision = uuid.uuid4()
    sync = uuid.uuid4()
    return [
        Source(id=base, project_id=pid, team_id=tid, type=SourceType.GITHUB, name="base"),
        Source(id=view, project_id=pid, team_id=tid, type=SourceType.GITHUB, name="view"),
        Sync(id=sync, source_id=base, project_id=pid),
        SourceRevision(
            id=revision,
            project_id=pid,
            base_source_id=base,
            materialized_source_id=view,
            commit_id="c" * 40,
            branch="main",
        ),
        SourceViewSelection(
            project_id=pid,
            user_id=uid,
            base_source_id=base,
            request_generation=uuid.uuid4(),
            status="ready",
            active_revision_id=revision,
        ),
        SourceSyncUnit(project_id=pid, team_id=tid, source_id=base, last_sync_id=sync),
        NodeSyncReview(
            project_id=pid,
            team_id=tid,
            source_id=base,
            unit_key="unit",
            entity_id=arm.code_file,
            user_id=uid,
            state="open",
            base_cursor_digest="d" * 64,
        ),
        OAuthState(
            state=uuid.uuid4().hex,
            provider="github",
            user_id=uid,
            redirect_uri="solus://z1",
            expires_at=utcnow() + timedelta(minutes=5),
            project_id=pid,
            source_id=base,
        ),
    ]


def _tz1_twin_rows(pid: uuid.UUID, tid: uuid.UUID, arm: FakeArm, source: uuid.UUID) -> list[Any]:
    artifact = uuid.uuid4()
    return [
        Artifact(
            id=artifact,
            project_id=pid,
            uri="local://z1",
            media_type="model/gltf-binary",
            storage_location=ArtifactStorage.LOCAL,
        ),
        CadTwinMesh(
            project_id=pid,
            team_id=tid,
            source_id=source,
            document_key="doc",
            element_key="el",
            export_revision="r1",
            export_fingerprint="f" * 64,
            keys=[],
            status="ready",
            artifact_id=artifact,
        ),
        BenchRunTwinPin(run_id=arm.robot, project_id=pid, team_id=tid, pin={}),
        HardwareSuggestion(
            project_id=pid,
            subject_ref="usb:z1",
            subject_kind="device",
            candidate_robot_id=arm.robot,
            confidence=0.5,
            tier="low",
        ),
        GraphEdge(
            project_id=pid,
            src_id=arm.parts[0],
            dst_id=arm.parts[1],
            relation_type="depends_on",
            domain_pair="electrical<->electrical",
        ),
    ]


def _tz1_agent_rows(pid: uuid.UUID, tid: uuid.UUID, uid: uuid.UUID) -> list[Any]:
    conversation, turn = uuid.uuid4(), uuid.uuid4()
    later = utcnow() + timedelta(minutes=5)
    return [
        Conversation(id=conversation, project_id=pid, team_id=tid),
        ConversationTurn(id=turn, conversation_id=conversation, project_id=pid, role=TurnRole.USER),
        ProposalOutcome(
            project_id=pid,
            tool="z1.tool",
            proposal_digest="p" * 64,
            decision="accepted",
            conversation_turn_id=turn,
        ),
        ToolConfirmation(
            project_id=pid,
            team_id=tid,
            user_id=uid,
            tool="z1.tool",
            summary="z1",
            expires_at=later,
            conversation_id=conversation,
        ),
        HardwareOperation(
            project_id=pid,
            user_id=uid,
            idempotency_key=uuid.uuid4(),
            operation="z1",
            payload_digest="h" * 64,
            response={},
            expires_at=later,
        ),
        SimSession(project_id=pid, provider="z1", session_id="z1", owner=SimSessionOwner.USER),
        ErrorSolution(project_id=pid, error_text="z1", domain=Domain.CODE),
        Job(project_id=pid, team_id=tid, kind=JobKind.SYNC),
        SourcingRequest(project_id=pid),
        WidgetLayout(project_id=pid, user_id=uid, layout=[]),
        WorkspaceLayout(project_id=pid),
    ]


async def _tz1_extension_rows(db: AsyncSession, pid: uuid.UUID) -> uuid.UUID:
    """An extension installed in the project (the extension itself is not the project's)."""
    publisher = ExtensionPublisher(display_name="z1")
    db.add(publisher)
    await db.flush()
    extension = Extension(slug=f"z1-{uuid.uuid4().hex[:8]}", publisher_id=publisher.id, name="z1")
    extension.summary = "z1"
    db.add(extension)
    await db.flush()
    version = ExtensionVersion(
        extension_id=extension.id,
        version="1.0.0",
        manifest={},
        bundle_storage=ArtifactStorage.LOCAL,
        content_hash="0" * 64,
        bundle_size_bytes=1,
    )
    db.add(version)
    await db.flush()
    db.add(ExtensionInstall(project_id=pid, extension_id=extension.id, version_id=version.id))
    db.add(
        ExtensionStorage(project_id=pid, extension_id=extension.id, key="k", value={}, size_bytes=2)
    )
    return extension.id


async def _tz1_fill_every_table(
    app: FastAPI, pid: uuid.UUID, tid: uuid.UUID, uid: uuid.UUID
) -> uuid.UUID:
    """One row (at least) in every table of the sweep, inserted directly except the arm."""
    async with app.state.sessionmaker() as db:
        arm = await seed_fake_arm(db, pid, user_id=uid)
        sources = _tz1_source_rows(pid, tid, uid, arm)
        rows = [*sources, *_tz1_twin_rows(pid, tid, arm, sources[0].id)]
        for row in [*rows, *_tz1_agent_rows(pid, tid, uid)]:
            db.add(row)  # one at a time: no relationships, so no flush order between tables
            await db.flush()
        extension = await _tz1_extension_rows(db, pid)
        await db.commit()
    return extension


async def _tz1_table_counts(app: FastAPI, pid: uuid.UUID) -> dict[str, int]:
    async with app.state.sessionmaker() as db:
        return {
            model.__tablename__: await db.scalar(
                select(func.count()).select_from(model).where(model.project_id == pid)
            )
            or 0
            for model in _TZ1_PROJECT_TABLES
        }


async def test_tz1_every_swept_table_goes_with_its_project(
    client: AsyncClient, app: FastAPI, alice_headers: dict[str, str]
) -> None:
    user = await me(client, alice_headers)
    team = await create_team(client, alice_headers)
    pid = uuid.UUID((await create_project(client, alice_headers, team["id"], "Full"))["id"])
    extension = await _tz1_fill_every_table(app, pid, uuid.UUID(team["id"]), uuid.UUID(user["id"]))
    filled = await _tz1_table_counts(app, pid)
    assert [name for name, count in filled.items() if count == 0] == []

    resp = await client.delete(f"/api/v1/projects/{pid}?confirm=true", headers=alice_headers)

    assert resp.status_code == 204, resp.text
    left = await _tz1_table_counts(app, pid)
    assert {name: count for name, count in left.items() if count} == {}
    async with app.state.sessionmaker() as db:
        assert await db.get(Extension, extension) is not None  # the catalogue's, not the project's


async def test_tz1_no_unordered_blocking_key_into_what_the_cascade_deletes(
    app: FastAPI,
) -> None:
    """The catalog's own answer: every table the project cascade deletes (by statement or by
    the database's CASCADE), and every RESTRICT / NO ACTION key into one of them. A new one
    must be ordered in `delete_projects_cascade` (and named in `_TZ1_ORDERED_BY_HAND`)."""
    async with app.state.sessionmaker() as db:
        fks = (await db.execute(_TZ1_FKS)).all()
    deleted = set(_TZ1_EXPLICIT)
    grew = True
    while grew:
        reached = {fk.src for fk in fks if fk.rule == "c" and fk.dst in deleted} - deleted
        deleted |= reached
        grew = bool(reached)
    blocking = {fk.conname for fk in fks if fk.dst in deleted and fk.rule in ("a", "r")}

    assert blocking == _TZ1_ORDERED_BY_HAND
