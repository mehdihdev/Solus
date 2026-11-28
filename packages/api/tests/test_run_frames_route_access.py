"""SOLUSDEV-330 P5-17: who reads a run's recorded video (P5 spec 1.9, decision 17, 6.B25).

The frames route is authenticated, member-only and team-scoped: a viewer role is 403, a camera
part hidden from a teammate is 404 to them until it moves into the graph, and another team's run
and artifact ids are unknown. A video segment is read through the frames route only: the generic
artifact routes and P4's sensor file route answer 404 for it, and P4's route still serves the
run's other sensor files.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from conftest import bearer
from fastapi import FastAPI
from fixtures.fake_arm import DEVICE_REF
from httpx import AsyncClient
from solus_api.graph import kinds
from solus_api.hardware.config import part_ref
from solus_api.livebench.runs.models import SensorReference
from solus_api.livebench.runs.recording_types import SensorSegment
from solus_api.livebench.session_stream_types import MEDIA_CODEC, MEDIA_PRODUCER
from solus_api.models import Membership, Role
from solus_api.services.artifacts import create_artifact
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team
from test_recorded_run_reader import _TRD_SERVO_A, _TRD_START, _trd_entity
from test_run_file_routes import _TRF_SENSOR, _trf_manifest, _trf_recorded, _trf_save, _trf_sensor
from test_run_file_routes_access import _tra_own_team
from test_run_recorder_video import _trv2_keys, _trv2_run, _trv2_sink, _trv2_stream
from test_run_recording_service import _loaded, _robot_session, _RrsRig, _stream
from test_run_recording_service import rig as rig
from test_run_subject import _arm, _hide

#: Minted at import, so it must outlive the whole test session (a full run can pass the hour).
_TRFRA_CAROL = bearer(
    sub="00000000-0000-0000-0000-0000000000c4", email="carol@example.com", expires_in=86_400
)


def _trfra_url(team: _Team, run_id: uuid.UUID, artifact_id: uuid.UUID) -> str:
    path = ("bench", "runs", str(run_id), "sensors", str(artifact_id), "frames")
    return team.url(*path) + "?from_ms=0"


async def _trfra_recorded(
    rig: _RrsRig, db: AsyncSession, tmp_path: Path
) -> tuple[uuid.UUID, uuid.UUID]:
    """Alice's run of her board with one camera stream of two key units: the run and the row."""
    manager, capture, session_id = await _trv2_run(rig, db, tmp_path / "spool")
    _trv2_keys(_trv2_sink(manager, session_id), 2, capture.info.started_at)
    await manager.stop(capture.info.id)
    (row,) = (await _loaded(db, rig, capture.info.id)).sensors
    return capture.info.id, row.artifact_id


async def test_the_frames_route_needs_a_session(rig: _RrsRig, client: AsyncClient) -> None:
    response = await client.get(_trfra_url(rig.team, uuid.uuid4(), uuid.uuid4()))

    assert response.status_code == 401


async def test_a_viewer_role_is_forbidden(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    run_id, artifact = await _trfra_recorded(rig, db, tmp_path)
    url = _trfra_url(rig.team, run_id, artifact)
    await db.execute(
        update(Membership).where(Membership.user_id == rig.bob.id).values(role=Role.VIEWER)
    )
    await db.commit()

    viewer = await client.get(url, headers=bob_headers)

    assert viewer.status_code == 403, viewer.text
    assert (await client.get(url, headers=alice_headers)).status_code == 200


async def test_a_camera_key_that_is_no_part_of_the_run_is_its_recorders_alone(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    """The camera's key is none of the run's parts': its rows are the recorder's alone
    (`recorder_only_devices`), so a teammate's visible manifest lists none of them."""
    run_id, artifact = await _trfra_recorded(rig, db, tmp_path)
    url = _trfra_url(rig.team, run_id, artifact)

    his = await client.get(url, headers=bob_headers)
    run = await client.get(rig.team.url("bench", "runs", str(run_id)), headers=bob_headers)

    assert (his.status_code, run.status_code) == (404, 200)
    assert (await client.get(url, headers=alice_headers)).status_code == 200


async def test_a_hidden_camera_part_is_404_to_a_teammate_until_it_moves_into_the_graph(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient,
    alice_headers: dict[str, str], bob_headers: dict[str, str],
) -> None:  # fmt: skip
    """Alice records her arm and a camera stream keyed as its second part, then keeps that part
    out of the graph: Bob reads the run, not the camera's video. A robot's part moves with its
    robot (409 alone), so she takes the arm out and adds it back: then Bob reads the video."""
    arm = await _arm(db, rig.project)
    session = await _robot_session(rig, arm)
    run = await rig.start([session.id], "Arm")
    servos = {part_ref(DEVICE_REF, str(n)): arm.parts[n - 1] for n in (1, 2)}
    for device, part in servos.items():
        await _stream(rig, session.id, device, part, **{"servo1.position": 1.0})
    camera = part_ref(DEVICE_REF, "2")
    sink = rig.captures.video_sink(session.id, _trv2_stream(device=camera))
    assert sink is not None
    _trv2_keys(sink, 2)
    await rig.stop(run_id=run.id)
    (row,) = (await _loaded(db, rig, run.id)).sensors
    url = _trfra_url(rig.team, run.id, row.artifact_id)

    await _hide(db, rig.alice.id, arm.parts[1])
    hidden = await client.get(url, headers=bob_headers)
    run_seen = await client.get(rig.team.url("bench", "runs", str(run.id)), headers=bob_headers)
    hers = await client.get(url, headers=alice_headers)
    await _hide(db, rig.alice.id, arm.robot, *arm.parts)
    graph = rig.team.url("hardware", "entities", str(arm.robot), "graph")
    added = await client.put(graph, headers=alice_headers, json={"in_graph": True})
    assert added.status_code == 200, added.text
    shown = await client.get(url, headers=bob_headers)

    assert (hidden.status_code, run_seen.status_code) == (404, 200), hidden.text
    assert hers.status_code == 200 and shown.status_code == 200, shown.text
    assert shown.content == hers.content


async def test_another_team_gets_404_for_a_teams_run_and_for_its_artifact_id(
    rig: _RrsRig, db: AsyncSession, app: FastAPI, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    """Carol's team B (no member of Alice's team) asks for team A's run under her own project
    and under A's, and for A's video id under a run of her own."""
    run_a, artifact_a = await _trfra_recorded(rig, db, tmp_path)
    team_b = await _tra_own_team(client, _TRFRA_CAROL, "Team B")
    run_b = await _trf_recorded(db, app, team_b)

    codes = [
        (await client.get(url, headers=_TRFRA_CAROL)).status_code
        for url in (
            _trfra_url(team_b, run_a, artifact_a),
            _trfra_url(rig.team, run_a, artifact_a),
            _trfra_url(team_b, run_b.run, artifact_a),
        )
    ]

    assert codes == [404, 404, 404]
    assert (
        await client.get(_trfra_url(rig.team, run_a, artifact_a), headers=alice_headers)
    ).status_code == 200


async def test_the_generic_artifact_routes_answer_404_for_a_video_segment(
    rig: _RrsRig, db: AsyncSession, client: AsyncClient, tmp_path: Path,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    _, artifact = await _trfra_recorded(rig, db, tmp_path)
    url = rig.team.url("artifacts", str(artifact))

    meta = await client.get(url, headers=alice_headers)
    content = await client.get(f"{url}/content", headers=alice_headers)

    assert (meta.status_code, content.status_code) == (404, 404)


async def _trfra_video_row(
    db: AsyncSession, app: FastAPI, team: _Team, data: bytes = b"\x89MCAP0\r\n"
) -> SensorReference:
    """A camera row with a segment, as a run's video segment is listed, its file `data`."""
    artifact = await create_artifact(
        db, app.state.artifact_store, project_id=team.project_id, created_by=team.alice_id,
        data=data, media_type="application/x-mcap", source_tool=None, tool_call_id=None,
    )  # fmt: skip
    segment = SensorSegment(
        from_at=_TRD_START, to_at=_TRD_START, codec=MEDIA_CODEC, producer=MEDIA_PRODUCER,
        width=640, height=360, frame_count=1,
    )  # fmt: skip
    return SensorReference(
        artifact_id=artifact.id, timestamp=_TRD_START, kind="camera", device_id=_TRD_SERVO_A,
        segment=segment,
    )  # fmt: skip


async def test_the_sensor_file_route_refuses_a_video_segment_and_serves_another_sensor_file(
    rig: _RrsRig, db: AsyncSession, app: FastAPI, client: AsyncClient,
    alice_headers: dict[str, str],
) -> None:  # fmt: skip
    """6.B25: a `camera` row with a `segment` is read through the frames route only."""
    team = rig.team
    robot = await _trd_entity(db, team.project_id, "arm", kinds.PHYSICAL_ROBOT)
    elbow = await _trd_entity(db, team.project_id, "elbow", kinds.PART)
    frame = await _trf_sensor(db, app, team)
    video = await _trfra_video_row(db, app, team)
    listed = _trf_manifest(robot, [(elbow, "elbow", _TRD_SERVO_A)], [], [frame])
    manifest = listed.model_copy(update={"sensors": [*listed.sensors, video]})
    run_id = await _trf_save(db, app, team, manifest)
    await db.commit()
    sensors = ("bench", "runs", str(run_id), "sensors")

    refused = await client.get(team.url(*sensors, str(video.artifact_id)), headers=alice_headers)
    served = await client.get(team.url(*sensors, str(frame)), headers=alice_headers)

    assert refused.status_code == 404, refused.text
    assert served.status_code == 200 and served.content == _TRF_SENSOR
