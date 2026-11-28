"""SOLUSDEV-330 P4-11: the generic artifact routes never serve a run's files (P4 spec 1.8).

A full-rate segment (`bench.recording`) and a sensor file a live run lists are the 404 of an
unknown artifact on `GET /artifacts/{id}` and `/content`, for the recorder and a teammate alike;
the run routes read them in the system view through `fetch_artifact_bytes`. Another team's id is
404, an ordinary artifact is unchanged, and no member can upload bytes as a segment."""

from __future__ import annotations

import io
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.core.errors import APIError
from solus_api.graph.read_scope import GraphReadScope, bind_scope, system_view
from solus_api.livebench.runs import store as run_store
from solus_api.livebench.runs.models import RunManifest, RunSummary, SensorReference
from solus_api.services.artifacts import RECORDING_TOOL, create_artifact, fetch_artifact_bytes
from sqlalchemy.ext.asyncio import AsyncSession
from test_in_graph import _Team, _team
from test_run_subject import _RS_START, _project_of

_TAR_BYTES = b"run file bytes"


async def _tar_upload(
    client: AsyncClient, team: _Team, headers: dict[str, str], **form: str
) -> Any:
    return await client.post(
        team.url("artifacts"),
        data={"media_type": "image/jpeg", **form},
        files={"file": ("frame.jpg", io.BytesIO(_TAR_BYTES), "application/octet-stream")},
        headers=headers,
    )


async def _tar_uploaded(client: AsyncClient, team: _Team, headers: dict[str, str]) -> str:
    response = await _tar_upload(client, team, headers)
    assert response.status_code == 201, response.text
    artifact_id: str = response.json()["data"]["artifact_id"]
    return artifact_id


async def _tar_codes(
    client: AsyncClient, team: _Team, artifact_id: str, *headers: dict[str, str]
) -> list[list[int]]:
    """The metadata and content routes' status codes, per member."""
    url = team.url("artifacts", artifact_id)
    return [
        [(await client.get(path, headers=member)).status_code for path in (url, f"{url}/content")]
        for member in headers
    ]


async def _tar_system_read(db: AsyncSession, app: FastAPI, team: _Team, artifact_id: str) -> bytes:
    """What a run route reads of the file as the recorder: in the system view, the bytes; in her
    own view, the 404 of an unknown artifact."""

    async def fetch() -> bytes:
        _, data = await fetch_artifact_bytes(
            db,
            app.state.artifact_store,
            project_id=team.project_id,
            artifact_id=uuid.UUID(artifact_id),
            requester_id=team.alice_id,
            ttl_seconds=3600,
            max_bytes=1024,
        )
        return data

    with bind_scope(GraphReadScope(team.project_id, viewer_id=team.alice_id)):
        with pytest.raises(APIError) as refused:
            await fetch()
        assert refused.value.status_code == 404
        with system_view():
            return await fetch()


async def _tar_listed(db: AsyncSession, app: FastAPI, team: _Team, sensor: str) -> None:
    """A finished live run of Alice's that lists `sensor` as one of its camera frames."""
    info = RunSummary.model_validate(
        {
            "id": str(uuid.uuid4()),
            "subject": {"kind": "parts", "part_ids": [str(uuid.uuid4())]},
            "name": "Camera sweep",
            "origin": "live",
            "status": "completed",
            "started_at": _RS_START,
        }
    )
    reference = SensorReference(
        artifact_id=uuid.UUID(sensor), timestamp=_RS_START, kind="camera", device_id="cam/0"
    )
    manifest = RunManifest(subject=info.subject, started_at=_RS_START, sensors=[reference])
    record = run_store.new_record(team.project_id, info, team.alice_id)
    db.add(record)
    await db.flush()
    await run_store.save(
        db, app.state.artifact_store, record, info, manifest, team.alice_id, final=True
    )


async def test_a_segment_is_unknown_on_the_generic_routes_for_the_recorder_and_a_teammate(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    segment = await create_artifact(
        db,
        app.state.artifact_store,
        project_id=team.project_id,
        created_by=team.alice_id,
        data=_TAR_BYTES,
        media_type="application/x-mcap",
        source_tool=RECORDING_TOOL,
        tool_call_id=None,
    )
    segment.retained = True
    await db.commit()

    codes = await _tar_codes(client, team, str(segment.id), alice_headers, bob_headers)
    assert codes == [[404, 404], [404, 404]]
    assert await _tar_system_read(db, app, team, str(segment.id)) == _TAR_BYTES


async def test_a_sensor_file_is_unknown_on_the_generic_routes_once_a_run_lists_it(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    sensor = await _tar_uploaded(client, team, alice_headers)
    assert await _tar_codes(client, team, sensor, alice_headers, bob_headers) == [[200, 200]] * 2

    await _tar_listed(db, app, team, sensor)

    assert await _tar_codes(client, team, sensor, alice_headers, bob_headers) == [[404, 404]] * 2
    assert await _tar_system_read(db, app, team, sensor) == _TAR_BYTES


async def test_another_teams_id_is_unknown_and_an_ordinary_artifact_is_unchanged(
    client: AsyncClient,
    app: FastAPI,
    db: AsyncSession,
    alice_headers: dict[str, str],
    bob_headers: dict[str, str],
) -> None:
    team = await _team(client, alice_headers, bob_headers)
    ordinary = await _tar_uploaded(client, team, alice_headers)
    sensor = await _tar_uploaded(client, team, alice_headers)
    await _tar_listed(db, app, team, sensor)
    elsewhere, _ = await _project_of(client, bob_headers)

    assert await _tar_codes(client, team, ordinary, alice_headers, bob_headers) == [[200, 200]] * 2
    content = await client.get(team.url("artifacts", ordinary, "content"), headers=bob_headers)
    assert content.content == _TAR_BYTES
    for artifact_id in (ordinary, sensor):
        url = f"/api/v1/projects/{elsewhere}/artifacts/{artifact_id}"
        assert (await client.get(url, headers=bob_headers)).status_code == 404
        assert (await client.get(f"{url}/content", headers=bob_headers)).status_code == 404


async def test_an_upload_naming_the_recording_tool_is_refused(
    client: AsyncClient, alice_headers: dict[str, str], bob_headers: dict[str, str]
) -> None:
    team = await _team(client, alice_headers, bob_headers)

    refused = await _tar_upload(client, team, bob_headers, source_tool=RECORDING_TOOL)

    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "validation_error"
    assert "reserved" in refused.json()["error"]["message"]
    allowed = await _tar_upload(client, team, bob_headers, source_tool="camera.frame")
    assert allowed.status_code == 201, allowed.text
