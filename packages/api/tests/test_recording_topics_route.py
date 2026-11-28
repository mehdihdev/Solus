"""SOLUSDEV-330 P6-16: a converted recording's channel table, as one viewer reads it (P6 spec
1.15, "The topics read"; 1.13 R3 and R4; decision 17).

The committed plain fixture is converted and filed by Alice: its joint channel resolves to a part
by `external_ref` and its first camera by the `ros2` alias. Alice (the importer) reads every
channel; her teammate Bob reads only the channels of parts he can see, never an unmapped one
(`real=True`), no candidate or robot name hidden from him, and a run of a part hidden from him
is the same 404 as an unknown or another team's run.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from solus_api.core.ratelimit import RateLimitMiddleware
from solus_api.graph import kinds
from solus_api.graph.read_scope import visibility_attrs
from solus_api.hardware.ssh_host_survey import MANAGED_BY
from solus_api.livebench.recordings.recording_mapping import ROS2_ALIAS_TAG
from solus_api.livebench.runs import recording_types as rt
from solus_api.livebench.runs import store as run_store
from solus_api.models import Domain, GraphEntity, Membership, Role
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from test_import_filing_visibility import _tifv_filed
from test_in_graph import _Team, _team
from test_run_file_routes import _trf_recorded
from test_run_file_routes_access import _tra_own_team
from test_run_frames_route_access import _TRFRA_CAROL

_TRTR_JOINT = "/joint_states/arm"
_TRTR_CAMERA = "/camera/image_raw"
_TRTR_IMU = "/imu/data"
_TRTR_SCAN = "/scan"
_TRTR_SCAN_TYPE = "sensor_msgs/msg/LaserScan"


@pytest.fixture
async def team(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> _Team:
    return await _team(client, alice_headers, bob_headers)


async def _trtr_entity(
    db: AsyncSession, team: _Team, name: str, *, kind: str = kinds.PART, **extra: Any
) -> GraphEntity:
    row = GraphEntity(
        project_id=team.project_id, kind=kind, domain=Domain.PROJECT, origin="manual", name=name,
        **extra,
    )  # fmt: skip
    db.add(row)
    await db.commit()
    return row


def _trtr_private(owner: uuid.UUID) -> dict[str, Any]:
    return visibility_attrs(in_graph=False, onboarded_by=owner)


async def _trtr_parts(db: AsyncSession, team: _Team, *, joint_private: bool = False) -> None:
    """The joint part (Alice's alone when `joint_private`), the aliased camera part, and three
    candidate names for `/imu/data`: one everyone sees, one Alice's, one Bob's."""
    flags = _trtr_private(team.alice_id) if joint_private else {}
    await _trtr_entity(db, team, "Arm joint", external_ref=_TRTR_JOINT, attrs=flags)
    alias = {"sim_aliases": [{"provider": ROS2_ALIAS_TAG, "device_id": _TRTR_CAMERA}]}
    await _trtr_entity(db, team, "Camera", attrs=alias)
    await _trtr_entity(db, team, "Data")
    await _trtr_entity(db, team, "data!", attrs=_trtr_private(team.alice_id))
    bob = uuid.UUID(team.bob["id"])
    await _trtr_entity(db, team, "DATA", attrs=_trtr_private(bob))


def _trtr_url(team: _Team, run_id: uuid.UUID) -> str:
    return team.url("bench", "runs", str(run_id), "topics")


async def _trtr_read(
    client: AsyncClient, team: _Team, run_id: uuid.UUID, headers: dict[str, str]
) -> dict[str, Any]:
    answer = await client.get(_trtr_url(team, run_id), headers=headers)
    assert answer.status_code == 200, answer.text
    data: dict[str, Any] = answer.json()["data"]
    return data


async def _trtr_source(db: AsyncSession, run_id: uuid.UUID) -> rt.RecordingSource:
    entity = await db.get(GraphEntity, run_id, populate_existing=True)
    assert entity is not None
    source = rt.RunRecording.model_validate(entity.attrs[run_store.RECORDING]).source
    assert source is not None
    return source


async def _trtr_part_ids(db: AsyncSession, team: _Team, *names: str) -> dict[str, str]:
    stmt = select(GraphEntity.name, GraphEntity.id).where(
        GraphEntity.project_id == team.project_id, GraphEntity.name.in_(names)
    )
    return {name: str(entity_id) for name, entity_id in (await db.execute(stmt)).tuples()}


async def test_the_importer_reads_every_channel_with_its_type_rate_kind_and_mapped_part(
    app: FastAPI, engine: AsyncEngine, db: AsyncSession, client: AsyncClient, team: _Team,
    tmp_path: Path, alice_headers: dict[str, str],
) -> None:  # fmt: skip
    await _trtr_parts(db, team)
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    source = await _trtr_source(db, run_id)
    read = await _trtr_read(client, team, run_id, alice_headers)
    assert read["channels"] == [channel.model_dump(mode="json") for channel in source.channels]
    assert len(read["channels"]) >= 8
    assert all(channel["type"] and channel["kind"] for channel in read["channels"])
    ids = await _trtr_part_ids(db, team, "Arm joint", "Camera")
    mapped = {c["device_id"]: c["part_id"] for c in read["channels"] if c["part_id"]}
    assert mapped == {_TRTR_JOINT: ids["Arm joint"], _TRTR_CAMERA: ids["Camera"]}
    assert read["candidates"][_TRTR_IMU] == ["Data", "data!"]
    assert (read["file_name"], read["format"], read["rebased"]) == (
        "bench_mcap_plain.mcap", "mcap", False,
    )  # fmt: skip
    assert read["duration_ms"] == source.duration_ms > 0
    assert (read["judged"], read["unchecked"], read["stop"]) == ("pending", 0, None)
    assert (read["robot_hint_name"], read["robot_hint_overlap"]) == (None, 0)


async def test_a_teammate_reads_the_mapped_visible_channels_only_and_no_hidden_name(
    app: FastAPI, engine: AsyncEngine, db: AsyncSession, client: AsyncClient, team: _Team,
    tmp_path: Path, bob_headers: dict[str, str],
) -> None:  # fmt: skip
    await _trtr_parts(db, team)
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    answer = await client.get(_trtr_url(team, run_id), headers=bob_headers)
    assert answer.status_code == 200, answer.text
    read = answer.json()["data"]
    assert [channel["device_id"] for channel in read["channels"]] == [_TRTR_CAMERA, _TRTR_JOINT]
    assert all(channel["part_id"] for channel in read["channels"])
    assert read["candidates"] == {}
    assert "data!" not in answer.text and _TRTR_IMU not in answer.text


async def test_a_run_whose_mapped_part_is_hidden_from_the_teammate_is_their_404(
    app: FastAPI, engine: AsyncEngine, db: AsyncSession, client: AsyncClient, team: _Team,
    tmp_path: Path, alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    await _trtr_parts(db, team, joint_private=True)
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    hidden = await client.get(_trtr_url(team, run_id), headers=bob_headers)
    unknown = await client.get(_trtr_url(team, uuid.uuid4()), headers=bob_headers)
    assert (hidden.status_code, unknown.status_code) == (404, 404)
    assert hidden.json() == unknown.json()
    assert (await client.get(_trtr_url(team, run_id), headers=alice_headers)).status_code == 200


async def test_a_recorded_session_with_no_source_is_404(
    app: FastAPI, db: AsyncSession, client: AsyncClient, team: _Team,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    run = await _trf_recorded(db, app, team)
    answer = await client.get(_trtr_url(team, run.run), headers=alice_headers)
    assert answer.status_code == 404, answer.text
    assert (await client.get(run.url(), headers=alice_headers)).status_code == 200


async def test_another_team_and_no_session_never_read_the_table(
    app: FastAPI, engine: AsyncEngine, client: AsyncClient, team: _Team, tmp_path: Path
) -> None:
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    team_b = await _tra_own_team(client, _TRFRA_CAROL, "Team B")
    theirs = [_trtr_url(team_b, run_id), _trtr_url(team, run_id)]
    codes = [(await client.get(url, headers=_TRFRA_CAROL)).status_code for url in theirs]
    assert codes == [404, 404]
    assert (await client.get(_trtr_url(team, run_id))).status_code == 401


async def test_a_viewer_role_is_403(
    app: FastAPI, engine: AsyncEngine, db: AsyncSession, client: AsyncClient, team: _Team,
    tmp_path: Path, bob_headers: dict[str, str],
) -> None:  # fmt: skip
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    bob = uuid.UUID(team.bob["id"])
    await db.execute(update(Membership).where(Membership.user_id == bob).values(role=Role.VIEWER))
    await db.commit()
    assert (await client.get(_trtr_url(team, run_id), headers=bob_headers)).status_code == 403


async def _trtr_hint_robot(db: AsyncSession, team: _Team) -> GraphEntity:
    """Alice's private robot, surveyed with the recording's `/scan` topic (R4)."""
    robot = await _trtr_entity(
        db, team, "Rover\n one", kind=kinds.PHYSICAL_ROBOT, attrs=_trtr_private(team.alice_id)
    )
    survey = {"managed_by": MANAGED_BY, "robot_id": str(robot.id), "type": _TRTR_SCAN_TYPE}
    row = GraphEntity(
        project_id=team.project_id, kind=kinds.ROS_TOPIC, domain=Domain.CODE, origin="manual",
        name=_TRTR_SCAN, attrs={**survey, **_trtr_private(team.alice_id)},
    )  # fmt: skip
    db.add(row)
    await db.commit()
    return robot


async def test_the_hint_s_robot_name_is_absent_for_a_viewer_who_cannot_see_the_robot(
    app: FastAPI, engine: AsyncEngine, db: AsyncSession, client: AsyncClient, team: _Team,
    tmp_path: Path, alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    robot = await _trtr_hint_robot(db, team)
    run_id = await _tifv_filed(app, engine, team, tmp_path)
    assert (await _trtr_source(db, run_id)).robot_hint == robot.id
    hers = await _trtr_read(client, team, run_id, alice_headers)
    answer = await client.get(_trtr_url(team, run_id), headers=bob_headers)
    assert answer.status_code == 200, answer.text
    his = answer.json()["data"]
    assert (hers["robot_hint_name"], hers["robot_hint_overlap"]) == ("Rover one", 1)
    assert (his["robot_hint_name"], his["robot_hint_overlap"]) == (None, 0)
    assert "Rover" not in answer.text and str(robot.id) not in answer.text


async def test_a_429_from_the_middleware_reaches_the_caller_as_rate_limited(
    client: AsyncClient, team: _Team, alice_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(RateLimitMiddleware, "_bump", lambda self, key, window: self._limit + 1)
    answer: Response = await client.get(_trtr_url(team, uuid.uuid4()), headers=alice_headers)
    assert (answer.status_code, answer.json()["error"]["code"]) == (429, "rate_limited")
