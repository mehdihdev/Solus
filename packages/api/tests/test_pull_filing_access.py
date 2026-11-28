"""SOLUSDEV-330 P10-19: who sees a robot copy filed into a run (decision 17; P10 spec 1.12 "Who
sees the filed data"). The filed devices go through the run's own manifest, so a teammate who may
read the run reads none of the robot's unresolved devices (they are the recorder's alone) and no
hidden part's rows; `recording.robot` names the SSH brain only to a reader who may see it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import create_project, create_team
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.graph.read_scope import GraphReadScope, bind_scope, visibility_attrs
from solus_api.livebench.robot_link import pull_filing as pf
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import PartEvidence, RunManifest
from solus_api.livebench.runs.run_visibility import load_visible
from solus_api.models import Domain, GraphEdge, GraphEntity
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from test_import_filing import _TifStore
from test_in_graph import _Team, _team
from test_pull_filing import ARM, HID, LEG, T0, World, tpf_file, tpf_run

_TPFA_TTL = 3600


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


def _tpfa_bob(team: _Team) -> uuid.UUID:
    return uuid.UUID(team.bob["id"])


async def _tpfa_entity(
    db: AsyncSession, team: _Team, name: str, *, kind: str = "part", hidden: bool = False
) -> GraphEntity:
    attrs = visibility_attrs(in_graph=not hidden, onboarded_by=team.alice_id)
    row = GraphEntity(
        project_id=team.project_id, domain=Domain.PROJECT, kind=kind, origin="manual", name=name,
        attrs=attrs,
    )  # fmt: skip
    db.add(row)
    await db.flush()
    return row


@pytest.fixture
async def filed(
    db: AsyncSession, engine: AsyncEngine, app: FastAPI, team: _Team, tmp_path: Path
) -> World:
    """Alice's finished run of an arm part and her hidden part; her robot copy holds both and an
    unresolved device, filed by her pull."""
    arm = await _tpfa_entity(db, team, "Arm joint")
    hid = await _tpfa_entity(db, team, "Private sensor", hidden=True)
    brain = await _tpfa_entity(db, team, "Robot computer", kind="onboard_brain", hidden=True)
    robot = await _tpfa_entity(db, team, "Arm robot", kind="physical_robot")
    for part in (arm, hid):
        db.add(
            GraphEdge(
                project_id=team.project_id, src_id=robot.id, dst_id=part.id,
                relation_type="contains", domain_pair="project<->project", origin="manual",
                created_at=T0 - timedelta(days=1),  # held before the run ran
            )
        )  # fmt: skip
    await db.commit()
    parts = [
        PartEvidence(entity_id=arm.id, name="Arm joint", device_id=ARM),
        PartEvidence(entity_id=hid.id, name="Private sensor", device_id=HID),
    ]
    maker = async_sessionmaker(engine, expire_on_commit=False)
    store = _TifStore(tmp_path / "artifacts")
    holes = {ARM: (1.0, 2.0), HID: (1.0, 2.0)}
    run_id = await tpf_run(
        maker, store, team.project_id, team.alice_id, parts, holes, robot_id=robot.id
    )
    (tmp_path / "spool").mkdir()
    world = World(
        maker, store, team.project_id, team.alice_id, run_id, brain.id, tmp_path / "spool"
    )
    await tpf_file(world, tmp_path / "000000.mcap", (ARM, HID, LEG))
    return world


async def _tpfa_visible(db: AsyncSession, world: World, viewer: uuid.UUID) -> RunManifest:
    with bind_scope(GraphReadScope(world.project_id, viewer_id=viewer)):
        entity = await run_store.record(db, world.project_id, world.run_id)
        return await load_visible(db, world.store, entity, viewer, _TPFA_TTL)


def _tpfa_devices(manifest: RunManifest) -> set[str]:
    rows = {row.device_id for row in manifest.overview}
    return rows | set(manifest.devices) | {packet.device_id for packet in manifest.packets}


async def test_the_recorder_reads_every_device_the_copy_filed(
    db: AsyncSession, filed: World
) -> None:
    manifest = await _tpfa_visible(db, filed, filed.recorder_id)
    assert {ARM, HID, LEG} <= _tpfa_devices(manifest)


async def test_a_teammate_reads_no_unresolved_robot_device_and_no_hidden_part(
    db: AsyncSession, filed: World, team: _Team
) -> None:
    manifest = await _tpfa_visible(db, filed, _tpfa_bob(team))
    devices = _tpfa_devices(manifest)
    assert ARM in devices
    assert LEG not in devices  # unresolved: the recorder's alone
    assert HID not in devices  # the onboarder's hidden part
    assert {part.device_id for part in manifest.parts} == {ARM}


async def _tpfa_seen(db: AsyncSession, world: World, viewer: uuid.UUID) -> rt.RunRecording:
    with bind_scope(GraphReadScope(world.project_id, viewer_id=viewer)):
        entity = await run_store.record(db, world.project_id, world.run_id)
        stored = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING])
        seen = await pf.robot_seen(db, world.project_id, stored)
    assert seen is not None
    return seen


async def test_the_brain_is_named_only_to_a_reader_who_may_see_it(
    db: AsyncSession, filed: World, team: _Team
) -> None:
    mine = (await _tpfa_seen(db, filed, filed.recorder_id)).robot
    theirs = (await _tpfa_seen(db, filed, _tpfa_bob(team))).robot
    assert mine is not None and mine.brain_id == filed.brain_id
    assert theirs is not None and theirs.brain_id is None
    assert theirs.model_dump(exclude={"brain_id"}) == mine.model_dump(exclude={"brain_id"})
    dumped = theirs.model_dump(mode="json")
    assert set(dumped) == set(rt.RobotPullOut.model_fields)  # counts and words only
    assert all(type(v) in (int, str) or v is None for v in dumped.values())


async def test_the_rows_a_copy_counted_are_stored_and_answered_to_no_reader(
    db: AsyncSession, filed: World, team: _Team
) -> None:
    stored = (await filed.recording()).model_dump(mode="json")
    assert stored.get("robot_rows")  # the filing's own note, for a later pull
    for viewer in (filed.recorder_id, _tpfa_bob(team)):
        assert (await _tpfa_seen(db, filed, viewer)).robot_rows is None


async def test_the_run_detail_names_the_brain_only_to_its_onboarder(
    client: AsyncClient,
    app: FastAPI,
    filed: World,
    team: _Team,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K33 (b), at the route: the onboarder reads the brain, a teammate from whom the SSH brain
    is hidden reads null and every other robot key equal, another team's project answers 404."""
    monkeypatch.setattr(app.state, "artifact_store", filed.store)  # where the copy was filed
    url = team.url("bench", "runs", str(filed.run_id))

    async def robot(headers: dict[str, str]) -> dict[str, object]:
        response = await client.get(url, headers=headers)
        assert response.status_code == 200, response.text
        assert "robot_rows" not in response.json()["data"]["recording"]  # never answered
        held: dict[str, object] = response.json()["data"]["recording"]["robot"]
        return held

    mine, theirs = await robot(alice_headers), await robot(bob_headers)
    assert mine["brain_id"] == str(filed.brain_id)
    assert theirs["brain_id"] is None
    assert {**theirs, "brain_id": mine["brain_id"]} == mine
    elsewhere = await create_project(
        client, bob_headers, (await create_team(client, bob_headers))["id"]
    )
    foreign = f"/api/v1/projects/{elsewhere['id']}/bench/runs/{filed.run_id}"
    assert (await client.get(foreign, headers=bob_headers)).status_code == 404


async def test_robot_seen_leaves_a_recording_without_a_copy_alone(
    db: AsyncSession, filed: World, team: _Team
) -> None:
    plain = rt.RunRecording(mode="full")
    with bind_scope(GraphReadScope(filed.project_id, viewer_id=_tpfa_bob(team))):
        assert await pf.robot_seen(db, filed.project_id, plain) is plain
        assert await pf.robot_seen(db, filed.project_id, None) is None
    gone = rt.RobotPullOut(
        brain_id=None, state="done", bytes_done=0, bytes_total=0, segments_done=0,
        segments_total=0, stopped_reason=None, filled_ms=0, filled_gaps=0,
        updated_at=datetime.now(UTC),
    )  # fmt: skip
    nameless = plain.model_copy(update={"robot": gone})
    assert await pf.robot_seen(db, filed.project_id, nameless) is nameless
