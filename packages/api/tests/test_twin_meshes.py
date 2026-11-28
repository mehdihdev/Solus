"""SOLUSDEV-330 P8-07: twin mesh rows, the lookup, the per-team cap, the dispatch and the
reserved artifact kind (spec 1.7, 1.12; docs/api/bench-scene.md "The twin").

A mesh row is one CAD element at one export revision. `request_meshes` makes the rows for the
visible leaves a person names, refuses at once what cannot have one, and holds a team to 64
young queued rows. A mesh's bytes are an owned, retained artifact (`bench.twin_mesh`): no
generic artifact route, upload, filing or import may reach one.
"""

from __future__ import annotations

import asyncio
import io
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.connectors import step_parser
from solus_api.core.errors import APIError
from solus_api.deps import ProjectContext
from solus_api.graph import kinds
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSummary, SensorReference
from solus_api.livebench.twin import twin_meshes
from solus_api.livebench.twin.twin_types import MeshRequestOut, TwinMeshRef, TwinReason
from solus_api.models import (
    CadTwinMesh,
    Domain,
    GraphEntity,
    Project,
    Source,
    SourceStatus,
    SourceType,
    Team,
    User,
    utcnow,
)
from solus_api.services.artifacts import OWNED_TOOLS, TWIN_MESH_TOOL, create_artifact
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team
from test_run_subject import _RS_START

_TTM_FP: Final = "f" * 64
_TTM_MESH: Final = b'{"a": {"vertices": [0, 0, 0, 1, 0, 0, 0, 1, 0]}}'


@dataclass(frozen=True)
class _TtmWorld:
    ctx: ProjectContext
    source: Source

    @property
    def project_id(self) -> uuid.UUID:
        return self.ctx.project.id

    @property
    def team_id(self) -> uuid.UUID:
        return self.ctx.team.id


async def _ttm_world(
    db: AsyncSession, *, status: SourceStatus = SourceStatus.CONNECTED
) -> _TtmWorld:
    user = User(supabase_user_id=f"sub-{uuid.uuid4()}", email="mesh@example.com")
    team = Team(name="mesh team")
    db.add_all([user, team])
    await db.flush()
    project = Project(team_id=team.id, name="mesh project")
    db.add(project)
    await db.flush()
    source = Source(
        project_id=project.id,
        team_id=team.id,
        name="CAD",
        type=SourceType.ONSHAPE,
        status=status,
        secret_ref="test-reference" if status == SourceStatus.CONNECTED else None,
        config={"documents": ["doc"]},
    )
    db.add(source)
    await db.flush()
    return _TtmWorld(ProjectContext(project=project, team=team, membership=None, user=user), source)


async def _ttm_leaf(
    db: AsyncSession,
    world: _TtmWorld,
    element: str,
    key: str,
    *,
    document: str = "doc",
    export: bool = True,
    **attrs: Any,
) -> GraphEntity:
    """One synced CAD leaf as the connector writes it (P8-03's two attrs unless not `export`)."""
    provenance: dict[str, Any] = {
        "document_id": document,
        "element_id": element,
        "observed_microversion": "m1",
        "is_assembly": False,
    }
    if export:
        provenance |= {"export_revision": "r1", "export_fingerprint": _TTM_FP}
    node = GraphEntity(
        project_id=world.project_id,
        source_id=world.source.id,
        kind=kinds.PART,
        domain=Domain.MECHANICAL,
        origin="connector",
        name=key,
        external_ref=f"{document}:{element}:{key}",
        attrs=provenance | attrs,
    )
    db.add(node)
    await db.flush()
    return node


async def _ttm_row(
    db: AsyncSession, world: _TtmWorld, element: str, keys: list[str], **values: Any
) -> CadTwinMesh:
    """A mesh row as the job leaves it (default: queued, young)."""
    row = CadTwinMesh(
        project_id=world.project_id,
        team_id=world.team_id,
        source_id=world.source.id,
        document_key="doc",
        element_key=element,
        export_revision="r1",
        export_fingerprint=_TTM_FP,
        keys=[{"key": key, "triangles": values.pop("each", None)} for key in keys],
        status=values.pop("status", "queued"),
        **values,
    )
    db.add(row)
    await db.flush()
    return row


async def _ttm_rows(db: AsyncSession, world: _TtmWorld) -> list[CadTwinMesh]:
    rows = await db.scalars(
        select(CadTwinMesh)
        .where(CadTwinMesh.project_id == world.project_id)
        .order_by(CadTwinMesh.document_key, CadTwinMesh.element_key)
        .execution_options(populate_existing=True)
    )
    return list(rows)


async def _ttm_count(db: AsyncSession, team_id: uuid.UUID) -> int:
    count = await db.scalar(
        select(func.count()).select_from(CadTwinMesh).where(CadTwinMesh.team_id == team_id)
    )
    return int(count or 0)


# ----------------------------------------------------------------------------- the rows


async def test_one_row_per_document_element_and_revision_for_visible_leaves_only(
    db: AsyncSession,
) -> None:
    world = await _ttm_world(db)
    named = [
        await _ttm_leaf(db, world, "e1", "k1"),
        await _ttm_leaf(db, world, "e1", "k0"),
        await _ttm_leaf(db, world, "e2", "k0"),
        await _ttm_leaf(db, world, "e1", "k0", document="doc2"),
        await _ttm_leaf(db, world, "e3", "k0", in_graph=False, onboarded_by=str(uuid.uuid4())),
        await _ttm_leaf(db, world, "e4", "k0", is_assembly=True),
    ]
    ids = [node.id for node in named]

    first = await twin_meshes.request_meshes(db, world.ctx, ids)
    await db.commit()
    rows = await _ttm_rows(db, world)

    assert [(row.document_key, row.element_key) for row in rows] == [
        ("doc", "e1"),
        ("doc", "e2"),
        ("doc2", "e1"),
    ]
    assert rows[0].keys == [{"key": "k0", "triangles": None}, {"key": "k1", "triangles": None}]
    assert {(row.status, row.reason, row.export_revision) for row in rows} == {
        ("queued", None, "r1")
    }
    assert {row.requested_by for row in rows} == {world.ctx.user.id}
    assert first.out == MeshRequestOut(queued=3, ready=0, refused=0)
    assert sorted(first.dispatch) == sorted(row.id for row in rows)
    assert not first.team_busy

    again = await twin_meshes.request_meshes(db, world.ctx, ids)
    await db.commit()

    assert len(await _ttm_rows(db, world)) == 3
    assert again.out == MeshRequestOut(queued=3, ready=0, refused=0)
    assert again.dispatch == ()


async def test_a_ready_or_refused_row_is_counted_and_never_queued_again(db: AsyncSession) -> None:
    world = await _ttm_world(db)
    ready, refused = await _ttm_leaf(db, world, "e1", "a"), await _ttm_leaf(db, world, "e2", "b")
    await _ttm_row(db, world, "e1", ["a"], status="ready", each=1, triangles=1)
    await _ttm_row(db, world, "e2", ["b"], status="refused", reason="too_large")

    done = await twin_meshes.request_meshes(db, world.ctx, [ready.id, refused.id])

    assert done.out == MeshRequestOut(queued=0, ready=1, refused=1)
    assert done.dispatch == ()
    assert await _ttm_count(db, world.team_id) == 2


@pytest.mark.parametrize("reason", ["connection_revoked", "no_stored_geometry", "no_geometry_here"])
async def test_refused_at_once_with_its_reason(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    revoked = reason == "connection_revoked"
    world = await _ttm_world(
        db, status=SourceStatus.DISCONNECTED if revoked else SourceStatus.CONNECTED
    )
    leaf = await _ttm_leaf(db, world, "e1", "k0", export=reason != "no_stored_geometry")
    if reason == "no_geometry_here":
        monkeypatch.setattr(step_parser, "step_reader_available", lambda: False)

    done = await twin_meshes.request_meshes(db, world.ctx, [leaf.id])

    assert done.out == MeshRequestOut(queued=0, ready=0, refused=1)
    assert done.refused == ((leaf.id, reason),)
    assert done.dispatch == ()
    assert await _ttm_count(db, world.team_id) == 0


async def test_another_projects_node_is_never_a_leaf_of_this_request(db: AsyncSession) -> None:
    mine, theirs = await _ttm_world(db), await _ttm_world(db)
    foreign = await _ttm_leaf(db, theirs, "e1", "k0")

    done = await twin_meshes.request_meshes(db, mine.ctx, [foreign.id])

    assert done.out == MeshRequestOut(queued=0, ready=0, refused=0)
    assert await _ttm_count(db, mine.team_id) == await _ttm_count(db, theirs.team_id) == 0


# --------------------------------------------------------------------------- the lookup


async def test_the_lookup_answers_each_reason(db: AsyncSession) -> None:
    world = await _ttm_world(db)
    leaves = {key: await _ttm_leaf(db, world, f"e{key}", key) for key in "abcd"}
    leaves["e"] = await _ttm_leaf(db, world, "ea", "e")
    ready = await _ttm_row(db, world, "ea", ["a"], status="ready", each=12, triangles=12)
    queued = await _ttm_row(db, world, "eb", ["b"])
    refused = await _ttm_row(db, world, "ec", ["c"], status="refused", reason="too_large")

    found = await twin_meshes.body_meshes(
        db, project_id=world.project_id, team_id=world.team_id, leaves=list(leaves.values())
    )
    by_key = {key: found[node.id] for key, node in leaves.items()}

    assert by_key["a"] == twin_meshes.BodyMesh(
        mesh=TwinMeshRef(mesh_id=ready.id, key="a", status="ready", triangles=12), reason=None
    )
    assert by_key["b"] == twin_meshes.BodyMesh(
        mesh=TwinMeshRef(mesh_id=queued.id, key="b", status="queued"), reason="preparing"
    )
    assert by_key["c"] == twin_meshes.BodyMesh(
        mesh=TwinMeshRef(mesh_id=refused.id, key="c", status="refused"), reason="too_large"
    )
    assert by_key["d"] == twin_meshes.BodyMesh(mesh=None, reason="no_stored_geometry")
    assert by_key["e"] == twin_meshes.BodyMesh(mesh=None, reason="over_twin_cap")


@pytest.mark.parametrize("reason", ["connection_revoked", "no_geometry_here"])
async def test_the_lookup_without_a_row_says_why_and_keeps_a_ready_mesh(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, reason: TwinReason
) -> None:
    revoked = reason == "connection_revoked"
    world = await _ttm_world(
        db, status=SourceStatus.DISCONNECTED if revoked else SourceStatus.CONNECTED
    )
    kept, missing = await _ttm_leaf(db, world, "e1", "a"), await _ttm_leaf(db, world, "e2", "b")
    ready = await _ttm_row(db, world, "e1", ["a"], status="ready", each=3, triangles=3)
    if not revoked:
        monkeypatch.setattr(step_parser, "step_reader_available", lambda: False)

    found = await twin_meshes.body_meshes(
        db, project_id=world.project_id, team_id=world.team_id, leaves=[kept, missing]
    )

    assert found[kept.id].mesh == TwinMeshRef(
        mesh_id=ready.id, key="a", status="ready", triangles=3
    )
    assert found[missing.id] == twin_meshes.BodyMesh(mesh=None, reason=reason)


async def test_a_leaf_past_its_elements_128th_is_over_twin_cap(db: AsyncSession) -> None:
    world = await _ttm_world(db)
    leaves = [await _ttm_leaf(db, world, "e1", f"k{index:03d}") for index in range(129)]

    done = await twin_meshes.request_meshes(db, world.ctx, [leaves[0].id, leaves[-1].id])
    (row,) = await _ttm_rows(db, world)

    assert done.out == MeshRequestOut(queued=1, ready=0, refused=0)
    assert [entry["key"] for entry in row.keys] == [f"k{index:03d}" for index in range(128)]
    row.status, row.triangles = "ready", 128
    row.keys = [{"key": entry["key"], "triangles": 1} for entry in row.keys]
    await db.flush()
    found = await twin_meshes.body_meshes(
        db, project_id=world.project_id, team_id=world.team_id, leaves=[leaves[0], leaves[-1]]
    )
    assert found[leaves[0].id].reason is None
    assert found[leaves[-1].id] == twin_meshes.BodyMesh(mesh=None, reason="over_twin_cap")


# --------------------------------------------------------------- the cap and staleness


async def test_a_team_holding_64_young_queued_rows_queues_nothing(db: AsyncSession) -> None:
    busy, other = await _ttm_world(db), await _ttm_world(db)
    for index in range(64):
        await _ttm_row(db, busy, f"busy{index}", ["k"])
    mine = await _ttm_leaf(db, busy, "fresh", "k0")
    theirs = await _ttm_leaf(db, other, "fresh", "k0")

    refused = await twin_meshes.request_meshes(db, busy.ctx, [mine.id])
    accepted = await twin_meshes.request_meshes(db, other.ctx, [theirs.id])

    assert refused.team_busy and refused.dispatch == ()
    assert refused.out == MeshRequestOut(queued=0, ready=0, refused=0)
    assert await _ttm_count(db, busy.team_id) == 64
    assert not accepted.team_busy and accepted.out.queued == 1
    assert await _ttm_count(db, other.team_id) == 1


async def test_stale_queued_rows_do_not_hold_the_team(db: AsyncSession) -> None:
    world = await _ttm_world(db)
    old = utcnow() - timedelta(seconds=601)
    for index in range(64):
        await _ttm_row(db, world, f"old{index}", ["k"], updated_at=old)
    leaf = await _ttm_leaf(db, world, "fresh", "k0")

    done = await twin_meshes.request_meshes(db, world.ctx, [leaf.id])

    assert not done.team_busy and done.out.queued == 1


async def test_a_queued_row_older_than_600_s_is_dispatched_again(db: AsyncSession) -> None:
    world = await _ttm_world(db)
    leaf = await _ttm_leaf(db, world, "e1", "k0")
    old = utcnow() - timedelta(seconds=601)
    row = await _ttm_row(db, world, "e1", ["k0"], updated_at=old)
    await db.commit()

    first = await twin_meshes.request_meshes(db, world.ctx, [leaf.id])
    await db.commit()
    second = await twin_meshes.request_meshes(db, world.ctx, [leaf.id])

    assert first.dispatch == (row.id,)
    assert first.out == MeshRequestOut(queued=1, ready=0, refused=0)
    (fresh,) = await _ttm_rows(db, world)
    assert fresh.updated_at > old + timedelta(seconds=300)
    assert second.dispatch == ()


# ----------------------------------------------------------------------------- dispatch


class _TtmPool:
    def __init__(self) -> None:
        self.jobs: list[tuple[Any, ...]] = []

    async def enqueue_job(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.jobs.append((name, *args))


async def test_the_dispatch_sends_one_arq_job_per_row_when_a_pool_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [uuid.UUID(int=1), uuid.UUID(int=2)]
    pool = _TtmPool()

    def refuse(*args: Any) -> bool:
        raise AssertionError("the in-process runner was used")

    monkeypatch.setattr(twin_meshes.TwinMeshJobs, "submit", refuse)

    assert await twin_meshes.dispatch_mesh_jobs(rows, arq_pool=pool)
    assert pool.jobs == [("twin_mesh_prepare", str(rows[0])), ("twin_mesh_prepare", str(rows[1]))]


async def test_the_dispatch_uses_the_in_process_runner_without_a_pool(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [uuid.UUID(int=3), uuid.UUID(int=4)]
    seen: list[uuid.UUID] = []
    both = asyncio.Event()

    async def prepared(deps: twin_meshes.MeshJobDeps, row_id: uuid.UUID) -> None:
        seen.append(row_id)
        if len(seen) == len(rows):
            both.set()

    monkeypatch.setattr(twin_meshes, "prepare_mesh", prepared)
    deps = twin_meshes.MeshJobDeps.of_app(app.state)
    try:
        assert await twin_meshes.dispatch_mesh_jobs(rows, deps=deps)
        await asyncio.wait_for(both.wait(), timeout=10)
    finally:
        await twin_meshes.close_process_runner()

    assert seen == rows


async def test_one_runner_per_process_and_closing_none_is_a_no_op() -> None:
    await twin_meshes.close_process_runner()
    first = twin_meshes.process_runner()
    assert twin_meshes.process_runner() is first
    await twin_meshes.close_process_runner()
    assert twin_meshes.process_runner() is not first
    await twin_meshes.close_process_runner()
    await twin_meshes.close_process_runner()


# --------------------------------------------------------------- the reserved artifact kind


async def _ttm_mesh_artifact(db: AsyncSession, app: FastAPI, team: _Team) -> uuid.UUID:
    """A mesh's bytes as the job keeps them: the owned kind, retained."""
    artifact = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=team.project_id,
        created_by=team.alice_id,
        data=_TTM_MESH,
        media_type="application/json",
        source_tool=TWIN_MESH_TOOL,
        tool_call_id=None,
    )
    artifact.retained = True
    await db.commit()
    return artifact.id


def test_the_twin_mesh_kind_is_owned() -> None:
    assert TWIN_MESH_TOOL == "bench.twin_mesh"
    assert TWIN_MESH_TOOL in OWNED_TOOLS


async def test_the_generic_artifact_routes_answer_404_to_the_requester_and_a_teammate(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    artifact_id = await _ttm_mesh_artifact(db, app, team)
    url = team.url("artifacts", str(artifact_id))

    for headers in (alice_headers, bob_headers):
        for path in (url, f"{url}/content"):
            answer = await client.get(path, headers=headers)
            assert answer.status_code == 404, answer.text
            assert answer.json()["error"]["code"] == "not_found"


async def test_filing_a_twin_mesh_by_id_is_refused_to_the_requester_and_a_teammate(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    artifact_id = await _ttm_mesh_artifact(db, app, team)
    body = {"kind": "artifact", "artifact_id": str(artifact_id), "name": "mesh.json"}

    for headers in (alice_headers, bob_headers):
        filed = await client.post(
            team.url("solus", "documentation", "entries"), json=body, headers=headers
        )
        assert filed.status_code == 404, filed.text
        assert filed.json()["error"]["code"] == "not_found"


async def test_an_upload_naming_the_twin_mesh_kind_is_refused(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    team = await _team(client, alice_headers, bob_headers)

    refused = await client.post(
        team.url("artifacts"),
        data={"media_type": "application/json", "source_tool": TWIN_MESH_TOOL},
        files={"file": ("mesh.json", io.BytesIO(_TTM_MESH), "application/octet-stream")},
        headers=bob_headers,
    )

    assert refused.status_code == 422, refused.text
    assert "reserved" in refused.json()["error"]["message"]


async def test_an_import_may_not_claim_a_twin_mesh_as_its_sensor_file(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    artifact_id = await _ttm_mesh_artifact(db, app, team)
    info = RunSummary.model_validate(
        {
            "id": str(uuid.uuid4()),
            "subject": {"kind": "parts", "part_ids": [str(uuid.uuid4())]},
            "name": "Imported run",
            "origin": "live",
            "status": "completed",
            "started_at": _RS_START,
        }
    )
    sensor = SensorReference(
        artifact_id=artifact_id, timestamp=_RS_START, kind="camera", device_id="cam/0"
    )
    manifest = RunManifest(subject=info.subject, started_at=_RS_START, sensors=[sensor])
    record = run_store.new_record(team.project_id, info, team.alice_id)
    db.add(record)
    await db.flush()

    with pytest.raises(APIError) as refused:
        await run_store.save(
            db, app.state.artifact_store, record, info, manifest, team.alice_id, final=True
        )

    assert refused.value.status_code == 404
