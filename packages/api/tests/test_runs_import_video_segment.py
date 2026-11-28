"""SOLUSDEV-330 P5 review A1 (entries 2 to 4): an import carries no video segment
(docs/api/bench-runs.md, "Imports").

`snapshot.portable_manifest` clears `segment` on every imported `sensors` row, as it clears
`segments` and `revisions`: only the recorder files a camera row with a segment, so the frames
route never parses bytes an importer chose. The sensor file stays a sensor file: P4's sensor file
route serves it, and the frames route answers 404 for its row.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import FastAPI
from httpx import AsyncClient
from solus_api.livebench.runs.models import RunManifest
from solus_api.livebench.runs.snapshot import portable_manifest
from solus_api.livebench.session_stream_types import MEDIA_CODEC, MEDIA_PRODUCER
from sqlalchemy.ext.asyncio import AsyncSession
from test_hardware_router import _hw_project, _robot
from test_run_analysis import manifest as _tri_fixture
from test_runs_import_v3 import _tri_base, _tri_file

_TRIV_FILE = b"\x89MCAP0\r\n an importer's own bytes"


def _triv_manifest(robot: uuid.UUID, sensor: uuid.UUID) -> RunManifest:
    """A version-3 manifest whose one `camera` row names `sensor` with a video segment."""
    started = _tri_fixture().started_at.isoformat()
    segment = {
        "from_at": started, "to_at": started, "codec": MEDIA_CODEC, "producer": MEDIA_PRODUCER,
        "width": 640, "height": 360, "frame_count": 1,
    }  # fmt: skip
    row = {
        "artifact_id": str(sensor), "timestamp": started, "kind": "camera",
        "device_id": "cam/0", "segment": segment,
    }  # fmt: skip
    data: dict[str, Any] = {**_tri_base(robot, 3), "sensors": [row]}
    return RunManifest.model_validate(data)


def test_portable_manifest_clears_every_sensor_rows_segment() -> None:
    given = _triv_manifest(uuid.uuid4(), uuid.uuid4())

    result = portable_manifest(given)

    (row,) = result.sensors
    assert row.segment is None
    assert row.model_dump(exclude={"segment"}) == given.sensors[0].model_dump(exclude={"segment"})
    assert given.sensors[0].segment is not None  # the manifest it was given is not changed


async def test_an_imported_camera_row_with_a_segment_is_kept_as_a_sensor_file_only(
    client: AsyncClient, app: FastAPI, db: AsyncSession, alice_headers: dict[str, str]
) -> None:
    project, _ = await _hw_project(client, alice_headers)
    robot = await _robot(client, alice_headers, project)
    project_id, robot_id = uuid.UUID(project), uuid.UUID(robot["id"])
    sensor = await _tri_file(db, app, project_id, _TRIV_FILE)
    manifest = _triv_manifest(robot_id, sensor).model_dump_json().encode()
    upload = await _tri_file(db, app, project_id, manifest)
    runs = f"/api/v1/projects/{project}/bench/runs"
    body = {"robot_id": robot["id"], "artifact_id": str(upload), "name": "In", "origin": "recorded"}

    imported = await client.post(f"{runs}/import", headers=alice_headers, json=body)
    assert imported.status_code == 201, imported.text
    run = f"{runs}/{imported.json()['data']['id']}"
    detail = await client.get(run, headers=alice_headers)
    frames = await client.get(f"{run}/sensors/{sensor}/frames?from_ms=0", headers=alice_headers)
    file = await client.get(f"{run}/sensors/{sensor}", headers=alice_headers)

    assert detail.status_code == 200, detail.text
    (row,) = detail.json()["data"]["manifest"]["sensors"]
    assert (row["artifact_id"], row["kind"], row["segment"]) == (str(sensor), "camera", None)
    assert frames.status_code == 404, frames.text
    assert file.status_code == 200 and file.content == _TRIV_FILE, file.text
