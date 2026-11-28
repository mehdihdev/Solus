"""SOLUSDEV-330 P8-35: twin meshes go with their source and their project, bytes included
(spec 1.7a; ADR-038 amendment).

A mesh outlives a revoked connection (so the twin still draws), so its deletion with its project
(and so with its team and an account deletion that deletes a team) and with its source is built
here: the mesh rows and their artifact rows go in the deleting transaction, the bytes only after
its commit, from the list that transaction built. A rolled-back transaction deletes no byte; a
store that fails is logged with the artifact id only; nothing else deletes a mesh.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Final

import pytest
from conftest import BOB, add_member, create_project, create_team, me
from httpx import AsyncClient
from solus_api.connectors.secrets import InMemorySecretStore
from solus_api.livebench.twin import twin_mesh_purge
from solus_api.livebench.twin.twin_mesh_purge import bind_twin_mesh_store, queue_twin_mesh_purge
from solus_api.models import (
    AccountConnection,
    Artifact,
    ArtifactStorage,
    CadTwinMesh,
    ConnectionStatus,
    Source,
    SourceStatus,
    SourceType,
)
from solus_api.services.artifacts import TWIN_MESH_TOOL
from solus_api.services.connections import revoke_connection
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

_TTMP_FP: Final = "f" * 64
_TTMP_BYTES: Final = b'{"a": {"vertices": [0, 0, 0, 1, 0, 0, 0, 1, 0]}}'
_TTMP_FAILURE: Final = "store down at /private/bucket/path"
_TTMP_WAIT: Final = 5.0


class _TtmpStore:
    """An artifact store in memory that records every delete (and can refuse them)."""

    backend = ArtifactStorage.LOCAL

    def __init__(self, *, fail: bool = False) -> None:
        self.blobs: dict[str, bytes] = {}
        self.deleted: list[str] = []
        self.fail = fail

    async def put(self, key: str, data: bytes) -> None:
        self.blobs[key] = data

    async def get(self, key: str) -> bytes:
        return self.blobs[key]

    async def delete(self, key: str) -> None:
        self.deleted.append(key)
        if self.fail:
            raise RuntimeError(_TTMP_FAILURE)
        self.blobs.pop(key, None)


@dataclass(frozen=True)
class _TtmpProject:
    team_id: uuid.UUID
    project_id: uuid.UUID


async def _ttmp_drain() -> None:
    await asyncio.wait_for(twin_mesh_purge._tmp_drain(), _TTMP_WAIT)


@pytest.fixture
async def ttmp_store() -> AsyncIterator[_TtmpStore]:
    store = _TtmpStore()
    bind_twin_mesh_store(store)
    try:
        yield store
    finally:
        await _ttmp_drain()
        bind_twin_mesh_store(None)


async def _ttmp_project(
    client: AsyncClient, headers: dict[str, str], *, team_id: str | None = None
) -> _TtmpProject:
    await me(client, headers)
    team = team_id or (await create_team(client, headers))["id"]
    project = await create_project(client, headers, team, name=f"P{uuid.uuid4().hex[:6]}")
    return _TtmpProject(uuid.UUID(team), uuid.UUID(project["id"]))


async def _ttmp_source(
    db: AsyncSession, where: _TtmpProject, connection_id: uuid.UUID | None = None
) -> uuid.UUID:
    source = Source(
        project_id=where.project_id,
        team_id=where.team_id,
        name="CAD",
        type=SourceType.ONSHAPE,
        status=SourceStatus.CONNECTED,
        connection_id=connection_id,
        config={"documents": ["doc"]},
    )
    db.add(source)
    await db.flush()
    return source.id


async def _ttmp_artifact(
    db: AsyncSession, store: _TtmpStore, project_id: uuid.UUID, tool: str = TWIN_MESH_TOOL
) -> uuid.UUID:
    artifact = Artifact(
        project_id=project_id,
        uri="artifact://mesh",
        media_type="application/json",
        storage_location=ArtifactStorage.LOCAL,
        source_tool=tool,
        retained=True,
    )
    db.add(artifact)
    await db.flush()
    await store.put(str(artifact.id), _TTMP_BYTES)
    return artifact.id


async def _ttmp_mesh(
    db: AsyncSession,
    store: _TtmpStore,
    where: _TtmpProject,
    source_id: uuid.UUID,
    element: str,
    *,
    artifact_id: uuid.UUID | None = None,
    queued: bool = False,
) -> uuid.UUID | None:
    """A mesh row with its bytes (a queued row has none); returns its artifact id."""
    if artifact_id is None and not queued:
        artifact_id = await _ttmp_artifact(db, store, where.project_id)
    db.add(
        CadTwinMesh(
            project_id=where.project_id,
            team_id=where.team_id,
            source_id=source_id,
            document_key="doc",
            element_key=element,
            export_revision="r1",
            export_fingerprint=_TTMP_FP,
            keys=[{"key": "k", "triangles": None}],
            status="queued" if queued else "ready",
            artifact_id=artifact_id,
        )
    )
    await db.flush()
    return artifact_id


async def _ttmp_seed(
    db: AsyncSession, store: _TtmpStore, where: _TtmpProject, *elements: str
) -> tuple[uuid.UUID, list[str]]:
    """One source with a ready mesh per element and one queued row; returns the artifact ids."""
    source_id = await _ttmp_source(db, where)
    ids = [await _ttmp_mesh(db, store, where, source_id, element) for element in elements]
    await _ttmp_mesh(db, store, where, source_id, "queued", queued=True)
    await db.commit()
    return source_id, [str(i) for i in ids if i is not None]


async def _ttmp_meshes(db: AsyncSession, **where: uuid.UUID) -> int:
    query = select(func.count()).select_from(CadTwinMesh)
    for column, value in where.items():
        query = query.where(getattr(CadTwinMesh, column) == value)
    return int(await db.scalar(query) or 0)


async def _ttmp_artifacts(db: AsyncSession, ids: list[str]) -> int:
    query = select(func.count()).select_from(Artifact)
    query = query.where(Artifact.id.in_([uuid.UUID(i) for i in ids]))
    return int(await db.scalar(query) or 0)


async def _ttmp_untouched(db: AsyncSession, store: _TtmpStore, ids: list[str]) -> None:
    """Every artifact id keeps its row and its bytes, and was never asked to be deleted."""
    assert await _ttmp_artifacts(db, ids) == len(ids)
    assert all(i in store.blobs for i in ids)
    assert not set(ids) & set(store.deleted)


async def _ttmp_gone(db: AsyncSession, store: _TtmpStore, ids: list[str]) -> None:
    assert await _ttmp_artifacts(db, ids) == 0
    assert not any(i in store.blobs for i in ids)


# ----------------------------------------------------------------------------- with the project


async def test_a_project_deletion_takes_its_meshes_rows_and_bytes(
    client: AsyncClient,
    db: AsyncSession,
    ttmp_store: _TtmpStore,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    theirs = await _ttmp_project(client, bob_headers)
    _, gone = await _ttmp_seed(db, ttmp_store, mine, "e1", "e2")
    _, kept = await _ttmp_seed(db, ttmp_store, theirs, "e1")
    other_kind = await _ttmp_artifact(db, ttmp_store, mine.project_id, tool="sim.model")
    await db.commit()

    resp = await client.delete(
        f"/api/v1/projects/{mine.project_id}?confirm=true", headers=alice_headers
    )
    assert resp.status_code == 204, resp.text
    await _ttmp_drain()

    assert sorted(ttmp_store.deleted) == sorted(gone)
    assert await _ttmp_meshes(db, project_id=mine.project_id) == 0
    await _ttmp_gone(db, ttmp_store, gone)
    assert str(other_kind) in ttmp_store.blobs  # no other artifact kind's bytes
    assert await _ttmp_meshes(db, project_id=theirs.project_id) == 2
    await _ttmp_untouched(db, ttmp_store, kept)


async def test_a_team_deletion_takes_every_project_s_meshes(
    client: AsyncClient,
    db: AsyncSession,
    ttmp_store: _TtmpStore,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    first = await _ttmp_project(client, alice_headers)
    second = await _ttmp_project(client, alice_headers, team_id=str(first.team_id))
    theirs = await _ttmp_project(client, bob_headers)
    _, one = await _ttmp_seed(db, ttmp_store, first, "e1")
    _, two = await _ttmp_seed(db, ttmp_store, second, "e1", "e2")
    _, kept = await _ttmp_seed(db, ttmp_store, theirs, "e1")

    resp = await client.delete(f"/api/v1/teams/{first.team_id}?confirm=true", headers=alice_headers)
    assert resp.status_code == 204, resp.text
    await _ttmp_drain()

    assert sorted(ttmp_store.deleted) == sorted(one + two)
    assert await _ttmp_meshes(db, team_id=first.team_id) == 0
    await _ttmp_gone(db, ttmp_store, one + two)
    await _ttmp_untouched(db, ttmp_store, kept)


async def test_an_account_deletion_that_deletes_a_team_takes_its_meshes(
    client: AsyncClient,
    db: AsyncSession,
    ttmp_store: _TtmpStore,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    theirs = await _ttmp_project(client, bob_headers)
    _, gone = await _ttmp_seed(db, ttmp_store, mine, "e1", "e2")
    _, kept = await _ttmp_seed(db, ttmp_store, theirs, "e1")

    resp = await client.delete("/api/v1/users/me", headers=alice_headers)
    assert resp.status_code == 204, resp.text
    await _ttmp_drain()

    assert sorted(ttmp_store.deleted) == sorted(gone)
    assert await _ttmp_meshes(db, team_id=mine.team_id) == 0
    await _ttmp_gone(db, ttmp_store, gone)
    await _ttmp_untouched(db, ttmp_store, kept)


# ------------------------------------------------------------------------------ with the source


@pytest.mark.parametrize("retain", [False, True])
async def test_a_source_disconnect_takes_that_source_s_meshes_only(
    client: AsyncClient,
    db: AsyncSession,
    ttmp_store: _TtmpStore,
    alice_headers: dict[str, str],
    retain: bool,
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    source_id, gone = await _ttmp_seed(db, ttmp_store, mine, "e1", "e2")
    other_id, kept = await _ttmp_seed(db, ttmp_store, mine, "e3")

    resp = await client.delete(
        f"/api/v1/projects/{mine.project_id}/sources/{source_id}",
        params={"retain_entities": str(retain).lower()},
        headers=alice_headers,
    )
    assert resp.status_code == 200, resp.text
    await _ttmp_drain()

    assert sorted(ttmp_store.deleted) == sorted(gone)
    assert await _ttmp_meshes(db, source_id=source_id) == 0
    await _ttmp_gone(db, ttmp_store, gone)
    assert await _ttmp_meshes(db, source_id=other_id) == 2
    await _ttmp_untouched(db, ttmp_store, kept)


# ------------------------------------------------------------------------- across teams


async def test_another_team_deleting_its_own_project_and_source_never_touches_mine(
    client: AsyncClient,
    db: AsyncSession,
    ttmp_store: _TtmpStore,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    first = await _ttmp_project(client, bob_headers)
    second = await _ttmp_project(client, bob_headers, team_id=str(first.team_id))
    _, kept = await _ttmp_seed(db, ttmp_store, mine, "e1", "e2")
    _, one = await _ttmp_seed(db, ttmp_store, first, "e1")
    their_source, two = await _ttmp_seed(db, ttmp_store, second, "e1")

    dropped = await client.delete(
        f"/api/v1/projects/{second.project_id}/sources/{their_source}", headers=bob_headers
    )
    deleted = await client.delete(
        f"/api/v1/projects/{first.project_id}?confirm=true", headers=bob_headers
    )
    refused = await client.delete(
        f"/api/v1/projects/{mine.project_id}?confirm=true", headers=bob_headers
    )
    assert (dropped.status_code, deleted.status_code) == (200, 204)
    assert refused.status_code in (403, 404)
    await _ttmp_drain()

    assert sorted(ttmp_store.deleted) == sorted(one + two)
    assert await _ttmp_meshes(db, project_id=mine.project_id) == 3
    await _ttmp_untouched(db, ttmp_store, kept)


async def test_a_teammate_s_source_disconnect_spares_the_team_s_other_projects(
    client: AsyncClient,
    db: AsyncSession,
    ttmp_store: _TtmpStore,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    first = await _ttmp_project(client, alice_headers)
    second = await _ttmp_project(client, alice_headers, team_id=str(first.team_id))
    await add_member(client, alice_headers, bob_headers, BOB, str(first.team_id))
    _, kept = await _ttmp_seed(db, ttmp_store, first, "e1")
    source_id, gone = await _ttmp_seed(db, ttmp_store, second, "e1")

    wrong = await client.delete(
        f"/api/v1/projects/{first.project_id}/sources/{source_id}", headers=bob_headers
    )
    assert wrong.status_code == 404
    right = await client.delete(
        f"/api/v1/projects/{second.project_id}/sources/{source_id}", headers=bob_headers
    )
    assert right.status_code == 200, right.text
    await _ttmp_drain()

    assert sorted(ttmp_store.deleted) == sorted(gone)
    await _ttmp_untouched(db, ttmp_store, kept)


# ----------------------------------------------------------------------- the commit decides


async def test_a_rolled_back_transaction_deletes_no_byte(
    client: AsyncClient, db: AsyncSession, ttmp_store: _TtmpStore, alice_headers: dict[str, str]
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    _, kept = await _ttmp_seed(db, ttmp_store, mine, "e1", "e2")

    assert await queue_twin_mesh_purge(db, project_ids=[mine.project_id]) == 3
    await db.rollback()
    await db.commit()  # the next commit of the same session finds no list
    await _ttmp_drain()

    assert ttmp_store.deleted == []
    assert await _ttmp_meshes(db, project_id=mine.project_id) == 3
    await _ttmp_untouched(db, ttmp_store, kept)


async def test_a_rolled_back_savepoint_deletes_no_byte_and_the_outer_commit_none(
    client: AsyncClient, db: AsyncSession, ttmp_store: _TtmpStore, alice_headers: dict[str, str]
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    source_id, kept = await _ttmp_seed(db, ttmp_store, mine, "e1")
    other_id, gone = await _ttmp_seed(db, ttmp_store, mine, "e2")

    assert await queue_twin_mesh_purge(db, source_id=other_id) == 2
    savepoint = await db.begin_nested()
    assert await queue_twin_mesh_purge(db, source_id=source_id) == 2
    await savepoint.rollback()
    await db.commit()
    await _ttmp_drain()

    assert ttmp_store.deleted == gone
    assert await _ttmp_meshes(db, source_id=source_id) == 2
    await _ttmp_untouched(db, ttmp_store, kept)


async def test_a_released_savepoint_is_no_commit_and_the_outer_rollback_deletes_nothing(
    client: AsyncClient, db: AsyncSession, ttmp_store: _TtmpStore, alice_headers: dict[str, str]
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    source_id, kept = await _ttmp_seed(db, ttmp_store, mine, "e1")

    async with db.begin_nested():
        assert await queue_twin_mesh_purge(db, source_id=source_id) == 2
    await _ttmp_drain()
    assert ttmp_store.deleted == []
    await db.rollback()
    await _ttmp_drain()

    assert ttmp_store.deleted == []
    assert await _ttmp_meshes(db, source_id=source_id) == 2
    await _ttmp_untouched(db, ttmp_store, kept)


async def test_nothing_named_purges_nothing(db: AsyncSession, ttmp_store: _TtmpStore) -> None:
    assert await queue_twin_mesh_purge(db) == 0
    await db.commit()
    await _ttmp_drain()
    assert ttmp_store.deleted == []


async def test_an_artifact_of_another_kind_named_by_a_mesh_row_keeps_its_bytes(
    client: AsyncClient, db: AsyncSession, ttmp_store: _TtmpStore, alice_headers: dict[str, str]
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    source_id = await _ttmp_source(db, mine)
    foreign = await _ttmp_artifact(db, ttmp_store, mine.project_id, tool="sim.model")
    await _ttmp_mesh(db, ttmp_store, mine, source_id, "e1", artifact_id=foreign)
    await db.commit()

    assert await queue_twin_mesh_purge(db, source_id=source_id) == 1
    await db.commit()
    await _ttmp_drain()

    assert ttmp_store.deleted == []
    await _ttmp_untouched(db, ttmp_store, [str(foreign)])


# ----------------------------------------------------------------------- the store's failures


async def test_a_failing_store_is_logged_by_id_only_and_the_route_still_answers(
    client: AsyncClient,
    db: AsyncSession,
    ttmp_store: _TtmpStore,
    alice_headers: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    ttmp_store.fail = True
    mine = await _ttmp_project(client, alice_headers)
    _, gone = await _ttmp_seed(db, ttmp_store, mine, "e1", "e2")

    with caplog.at_level(logging.WARNING, logger="solus.livebench.twin.mesh_purge"):
        resp = await client.delete(
            f"/api/v1/projects/{mine.project_id}?confirm=true", headers=alice_headers
        )
        await _ttmp_drain()
    assert resp.status_code == 204, resp.text

    assert sorted(ttmp_store.deleted) == sorted(gone)
    assert await _ttmp_meshes(db, project_id=mine.project_id) == 0
    lines = [r.getMessage() for r in caplog.records if r.name == "solus.livebench.twin.mesh_purge"]
    assert sorted(i for i in gone if any(i in line for line in lines)) == sorted(gone)
    assert not any(_TTMP_FAILURE in line or "private" in line for line in lines)
    assert all(r.exc_info is None for r in caplog.records if r.name.endswith("mesh_purge"))


async def test_with_no_store_bound_the_rows_go_and_the_bytes_are_a_logged_count(
    client: AsyncClient,
    db: AsyncSession,
    ttmp_store: _TtmpStore,
    alice_headers: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    _, kept = await _ttmp_seed(db, ttmp_store, mine, "e1", "e2")
    bind_twin_mesh_store(None)

    with caplog.at_level(logging.WARNING, logger="solus.livebench.twin.mesh_purge"):
        resp = await client.delete(
            f"/api/v1/projects/{mine.project_id}?confirm=true", headers=alice_headers
        )
        await _ttmp_drain()
    assert resp.status_code == 204, resp.text

    assert ttmp_store.deleted == []
    assert await _ttmp_meshes(db, project_id=mine.project_id) == 0
    assert all(i in ttmp_store.blobs for i in kept)
    lines = [r.getMessage() for r in caplog.records if r.name == "solus.livebench.twin.mesh_purge"]
    assert any("count=2" in line for line in lines)
    assert not any(i in line for i in kept for line in lines)


async def test_past_the_bound_the_rest_is_a_logged_count(
    client: AsyncClient,
    db: AsyncSession,
    ttmp_store: _TtmpStore,
    alice_headers: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    elements = [f"e{n}" for n in range(twin_mesh_purge._TMP_MAX_IDS + 3)]
    _, ids = await _ttmp_seed(db, ttmp_store, mine, *elements)

    with caplog.at_level(logging.WARNING, logger="solus.livebench.twin.mesh_purge"):
        assert await queue_twin_mesh_purge(db, project_ids=[mine.project_id]) == len(ids) + 1
        await db.commit()
        await _ttmp_drain()

    assert len(ttmp_store.deleted) == twin_mesh_purge._TMP_MAX_IDS
    assert set(ttmp_store.deleted) <= set(ids)
    lines = [r.getMessage() for r in caplog.records if r.name == "solus.livebench.twin.mesh_purge"]
    assert any("count=3" in line for line in lines)


# ------------------------------------------------------------------------- nothing else deletes


async def test_a_revoked_connection_deletes_no_mesh(
    client: AsyncClient, db: AsyncSession, ttmp_store: _TtmpStore, alice_headers: dict[str, str]
) -> None:
    mine = await _ttmp_project(client, alice_headers)
    owner = uuid.UUID((await me(client, alice_headers))["id"])
    connection = AccountConnection(
        user_id=owner,
        provider=SourceType.ONSHAPE,
        status=ConnectionStatus.CONNECTED,
        account_external_id="acct-ttmp",
    )
    db.add(connection)
    await db.flush()
    source_id = await _ttmp_source(db, mine, connection.id)
    kept = [str(await _ttmp_mesh(db, ttmp_store, mine, source_id, "e1"))]
    await db.commit()

    assert await revoke_connection(db, InMemorySecretStore(), connection) == 1
    await db.commit()
    await _ttmp_drain()

    assert ttmp_store.deleted == []
    assert await _ttmp_meshes(db, source_id=source_id) == 1
    await _ttmp_untouched(db, ttmp_store, kept)
