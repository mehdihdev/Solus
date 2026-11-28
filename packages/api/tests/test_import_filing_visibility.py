"""SOLUSDEV-330 P6-13: who sees a filed recording (P6 spec 1.12 step 4, Q11(a), decision 17).

A run whose mapped part is the importer's hidden part is hidden like the part: a teammate never
finds it. A run with no mapped part is listed for the teammate, but its unmapped channels are the
importer's alone (`real=True`): the teammate's manifest names no device, and the detail answers
`recording` without its `source` and with P5b's per-camera totals rule."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph import kinds
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.livebench.recordings.import_filing import (
    FilingRefusedError,
    file_recording,
    refile_mapping,
)
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, manifest_devices
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.models import Domain, GraphEntity, Project, Team, User
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_import_filing import _tif_convert, _TifStore
from test_in_graph import _Team, _team

_TIFV_JOINT = "/joint_states/arm"
_TIFV_SCAN = "/scan"


async def _tifv_filed(app: FastAPI, engine: AsyncEngine, team: _Team, tmp_path: Path) -> uuid.UUID:
    """The plain fixture converted and filed by Alice, with no robot."""
    run_id, converted = await _tif_convert(tmp_path)
    await file_recording(
        async_sessionmaker(engine, expire_on_commit=False), app.state.artifact_store,
        project_id=team.project_id, user_id=team.alice_id, run_id=run_id,
        name="bench_mcap_plain.mcap", robot_id=None, source_bytes=1_377_584, converted=converted,
    )  # fmt: skip
    return run_id


def _tifv_scope(team: _Team, viewer: uuid.UUID) -> GraphReadScope:
    return GraphReadScope(team.project_id, viewer_id=viewer)


async def _tifv_listed(db: AsyncSession, team: _Team, viewer: uuid.UUID) -> list[uuid.UUID]:
    with bind_scope(_tifv_scope(team, viewer)):
        rows, _ = await run_store.list_records(db, team.project_id, viewer, limit=50, cursor=None)
    return [row.id for row in rows]


async def _tifv_found(db: AsyncSession, team: _Team, viewer: uuid.UUID, run_id: uuid.UUID) -> bool:
    with bind_scope(_tifv_scope(team, viewer)):
        try:
            await run_store.record(db, team.project_id, run_id)
        except APIError as exc:
            assert exc.status_code == 404
            return False
    return True


async def _tifv_visible(
    db: AsyncSession, app: FastAPI, team: _Team, viewer: uuid.UUID, run_id: uuid.UUID
) -> RunManifest:
    with bind_scope(_tifv_scope(team, viewer)):
        entity = await run_store.record(db, team.project_id, run_id)
        ttl = app.state.settings.artifact_ttl_seconds
        return await load_visible(db, app.state.artifact_store, entity, viewer, ttl)


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


async def test_a_run_of_the_importer_s_hidden_part_is_never_found_by_a_teammate(
    team: _Team, app: FastAPI, engine: AsyncEngine, db: AsyncSession, tmp_path: Path
) -> None:
    hidden = GraphEntity(
        project_id=team.project_id, kind=kinds.PART, domain=Domain.PROJECT, origin="manual",
        name="Private joint", external_ref=_TIFV_JOINT,
        attrs=visibility_attrs(in_graph=False, onboarded_by=team.alice_id),
    )  # fmt: skip
    db.add(hidden)
    await db.commit()
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    bob = uuid.UUID(team.bob["id"])
    assert await _tifv_found(db, team, team.alice_id, run_id)
    manifest = await _tifv_visible(db, app, team, team.alice_id, run_id)
    assert [part.entity_id for part in manifest.parts] == [hidden.id]
    assert not await _tifv_found(db, team, bob, run_id)
    assert run_id not in await _tifv_listed(db, team, bob)
    assert run_id in await _tifv_listed(db, team, team.alice_id)


async def test_a_run_with_no_mapped_part_is_listed_for_a_teammate_with_no_device_in_it(
    team: _Team, app: FastAPI, engine: AsyncEngine, db: AsyncSession, tmp_path: Path
) -> None:
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    bob = uuid.UUID(team.bob["id"])
    assert run_id in await _tifv_listed(db, team, bob)
    theirs = await _tifv_visible(db, app, team, bob, run_id)
    assert manifest_devices(theirs) == [] and theirs.sensors == [] and theirs.packets == []
    mine = await _tifv_visible(db, app, team, team.alice_id, run_id)
    assert manifest_devices(mine) and mine.sensors


async def _tifv_recording(
    client: AsyncClient, team: _Team, headers: dict[str, str], run_id: uuid.UUID
) -> dict[str, Any]:
    url = f"/api/v1/projects/{team.project}/bench/runs/{run_id}"
    answer = await client.get(url, headers=headers)
    assert answer.status_code == 200, answer.text
    recording: dict[str, Any] = answer.json()["data"]["recording"]
    return recording


async def test_the_detail_answers_recording_without_its_source_and_per_camera_totals(
    team: _Team, app: FastAPI, engine: AsyncEngine, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    theirs = await _tifv_recording(client, team, bob_headers, run_id)
    mine = await _tifv_recording(client, team, alice_headers, run_id)
    assert "source" not in theirs and "source" not in mine
    assert "sensor_devices" not in theirs and "sensor_devices" not in mine
    assert mine["sensor_bytes"] > 0
    assert (theirs["sensor_bytes"], theirs["sensor_dropped"], theirs["sensor_gaps"]) == (0, 0, [])
    assert theirs["bytes"] == mine["bytes"] > 0


# ── C6(a): a teammate's robot hidden from the importer is never a run's robot ──────────────────


async def _tifv_runs(db: AsyncSession, project_id: uuid.UUID) -> int:
    stmt = select(func.count()).where(
        GraphEntity.project_id == project_id, GraphEntity.kind == run_store.RUN_KIND
    )
    return int(await db.scalar(stmt) or 0)


async def test_a_teammate_s_robot_hidden_from_the_importer_is_refused_before_any_byte(
    team: _Team, engine: AsyncEngine, db: AsyncSession, tmp_path: Path
) -> None:
    bob = uuid.UUID(team.bob["id"])
    robot = GraphEntity(
        project_id=team.project_id, kind="physical_robot", domain=Domain.PROJECT, origin="manual",
        name="Bob's private arm", attrs=visibility_attrs(in_graph=False, onboarded_by=bob),
    )  # fmt: skip
    db.add(robot)
    await db.commit()
    run_id, converted = await _tif_convert(tmp_path)
    artifacts = _TifStore(tmp_path / "artifacts")
    with pytest.raises(FilingRefusedError) as refused:
        await file_recording(
            async_sessionmaker(engine, expire_on_commit=False), artifacts,
            project_id=team.project_id, user_id=team.alice_id, run_id=run_id,
            name="bench_mcap_plain.mcap", robot_id=robot.id, source_bytes=1_377_584,
            converted=converted,
        )  # fmt: skip
    assert refused.value.failure.reason == "filing_failed"
    assert artifacts.puts == []
    assert await _tifv_runs(db, team.project_id) == 0


# ── C6(b): who may re-file a mapping: a member who sees both the run and the part ─────────────


async def _tifv_stored(
    maker: async_sessionmaker[AsyncSession], app: FastAPI, team: _Team, run_id: uuid.UUID
) -> tuple[str, bytes]:
    """The run's stored row (its attrs, recording included) and its manifest's stored bytes."""
    async with maker() as session:
        with bind_scope(_tifv_scope(team, team.alice_id)):
            entity = await run_store.record(session, team.project_id, run_id)
        attrs = json.dumps(entity.attrs, sort_keys=True)
        manifest = await app.state.artifact_store.get(str(entity.attrs["checkpoint_id"]))
    return attrs, manifest


async def _tifv_outsider(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID]:
    """A member of another team, and that team's project."""
    user = User(supabase_user_id=str(uuid.uuid4()), email=f"{uuid.uuid4()}@example.test")
    other = Team(name="Elsewhere")
    db.add_all([user, other])
    await db.flush()
    project = Project(team_id=other.id, name="Elsewhere", created_by=user.id)
    db.add(project)
    await db.commit()
    return user.id, project.id


async def test_refile_mapping_answers_one_false_for_a_hidden_run_another_team_and_no_run(
    team: _Team, app: FastAPI, engine: AsyncEngine, db: AsyncSession, tmp_path: Path
) -> None:
    hidden = GraphEntity(
        project_id=team.project_id, kind=kinds.PART, domain=Domain.PROJECT, origin="manual",
        name="Private joint", external_ref=_TIFV_JOINT,
        attrs=visibility_attrs(in_graph=False, onboarded_by=team.alice_id),
    )  # fmt: skip
    scanner = GraphEntity(
        project_id=team.project_id, kind=kinds.PART, domain=Domain.PROJECT, origin="manual",
        name="Scanner",
    )  # fmt: skip
    db.add_all([hidden, scanner])
    await db.commit()
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    outsider, elsewhere = await _tifv_outsider(db)
    before = await _tifv_stored(maker, app, team, run_id)

    async def refile(project_id: uuid.UUID, user_id: uuid.UUID, run: uuid.UUID) -> bool:
        return await refile_mapping(
            maker, app.state.artifact_store, project_id=project_id, user_id=user_id, run_id=run,
            part_id=scanner.id, device_id=_TIFV_SCAN,
        )  # fmt: skip

    answers = [
        await refile(team.project_id, uuid.UUID(team.bob["id"]), run_id),  # the run is hidden
        await refile(elsewhere, outsider, run_id),  # another team's member, in their project
        await refile(team.project_id, team.alice_id, uuid.uuid4()),  # no such run
    ]
    assert answers == [False, False, False]
    assert await _tifv_stored(maker, app, team, run_id) == before
    # the control: the importer, who sees both, may map the very same channel
    assert await refile(team.project_id, team.alice_id, run_id) is True
    assert await _tifv_stored(maker, app, team, run_id) != before
